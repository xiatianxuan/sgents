"""
sgents 核心运行时。

把三个底层模块串起来，形成可被 CLI 调用的 AutoGen Agent 执行链路：

    API Key（系统凭据） -> 模型客户端 -> 工具集 -> Agent/团队 -> 任务结果

本模块对 AutoGen 的导入都放在函数内部，因此即使某个可选依赖缺失，
CLI 界面仍能启动，只有真正执行任务时才会报错。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Final, Sequence

from ._api_key_tools import APIKeyError, APIKeyManager
from ._atomic_tools import AtomicTools
from ._save_config import ConfigManager, config_manager

__all__ = [
    "AgentRunner",
    "AgentRunError",
    "TaskType",
    "TaskRecord",
    "TaskHistory",
    "TaskRunResult",
    "run_task",
    "configure_api_key",
]


class AgentRunError(RuntimeError):
    """Agent 执行失败时抛出的异常。"""


class TaskType(StrEnum):
    """任务类型。"""

    WEB_SCRAPING = "网页爬取"
    DATA_PROCESSING = "数据处理"
    FILE_OPERATIONS = "文件操作"
    SYSTEM_COMMAND = "系统命令"
    MULTI_AGENT = "多 Agent 协作"


DEFAULT_COMPATIBLE_MODEL_INFO: Final[dict[str, Any]] = {
    "vision": False,
    "function_calling": True,
    "json_output": True,
    "family": "unknown",
    "structured_output": False,
}
"""OpenAI 兼容服务未显式配置模型能力时使用的保守默认值。"""


@dataclass
class TaskRunResult:
    """一次 Agent 任务的执行结果。"""

    output: str
    messages: list[Any] = field(default_factory=list)
    stop_reason: str | None = None
    success: bool = True


@dataclass
class TaskRecord:
    """持久化到本地历史文件中的任务记录。"""

    task_type: str
    description: str
    output: str
    success: bool
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


def _extract_text(messages: Sequence[Any]) -> str:
    """从 AutoGen 返回的消息列表中取最后一段纯文本内容。"""
    for message in reversed(messages):
        content = getattr(message, "content", None)
        if isinstance(content, str):
            text = content.strip()
            if text:
                return text
    return ""


def _is_review_approval(message: Any) -> bool:
    """判断消息是否为 Reviewer 发出的精确审批标记。"""
    return (
        getattr(message, "source", None) == "Reviewer"
        and isinstance(getattr(message, "content", None), str)
        and message.content.strip() == "APPROVE"
    )


def _has_review_approval(messages: Sequence[Any]) -> bool:
    """判断消息列表中是否包含 Reviewer 的审批标记。"""
    return any(_is_review_approval(message) for message in messages)


class AgentRunner:
    """AutoGen Agent 执行器。

    负责读取配置、构建模型客户端与工具集，并执行单 Agent 或多 Agent 协作任务。
    """

    def __init__(
        self,
        config: ConfigManager | None = None,
        api_keys: APIKeyManager | None = None,
    ) -> None:
        self.config = config or config_manager
        self.api_keys = api_keys or APIKeyManager()
        self._atomic_tools: AtomicTools | None = None

    @property
    def atomic_tools(self) -> AtomicTools:
        """延迟创建工具集实例。"""
        if self._atomic_tools is None:
            self._atomic_tools = AtomicTools(self.config.to_config())
        return self._atomic_tools

    @property
    def max_turns(self) -> int:
        try:
            return max(1, int(self.config.get("max_turns", 20)))
        except (TypeError, ValueError):
            return 20

    def _api_key_username(self) -> str:
        value = str(self.config.get("api_key_username") or "default").strip()
        return value or "default"

    def _get_api_key(self) -> str:
        username = self._api_key_username()
        api_key = self.api_keys.get_api_key(username)
        if not api_key:
            raise APIKeyError(
                "未找到 API Key。请先在「配置设置 → 设置 API Key」中保存，"
                "或调用 configure_api_key(...) / api_key_manager.set_api_key(...)。"
            )
        return api_key

    def _build_model_client(self) -> Any:
        from autogen_ext.models.openai import OpenAIChatCompletionClient

        model = str(self.config.get("model") or "gpt-4o-mini").strip()
        base_url = str(self.config.get("base_url") or "").strip() or None

        kwargs: dict[str, Any] = {"model": model, "api_key": self._get_api_key()}
        if base_url:
            kwargs["base_url"] = base_url
            configured_model_info = self.config.get("model_info")
            if configured_model_info is None:
                kwargs["model_info"] = DEFAULT_COMPATIBLE_MODEL_INFO.copy()
            elif isinstance(configured_model_info, dict):
                kwargs["model_info"] = configured_model_info.copy()
            else:
                raise AgentRunError("model_info 必须是 JSON 对象或 null。")
        return OpenAIChatCompletionClient(**kwargs)

    def _wrap_tool(self, func: Any, name: str, description: str) -> Any:
        """把异步工具方法包装成 AutoGen 可识别的工具对象。"""
        try:
            from autogen_core.tools import FunctionTool

            return FunctionTool(func, name=name, description=description)
        except Exception:
            return func

    def _make_tools(self) -> list[Any]:
        tools = self.atomic_tools
        candidates: list[tuple[str, Any, str]] = [
            ("make_new_dir", tools.make_new_dir, "在工作区内创建新目录。"),
            ("write_in_file", tools.write_in_file, "向工作区内文件写入内容（覆盖模式）。"),
            ("append_to_file", tools.append_to_file, "向工作区内文件追加内容。"),
            ("read_file", tools.read_file, "读取工作区内文件的内容。"),
            ("list_files", tools.list_files, "列出工作区目录中的文件和子目录。"),
        ]
        if tools.command_execution_available:
            candidates.extend(
                [
                    ("execute_command", tools.execute_command, "在 Sandboxie 中执行系统命令。"),
                    ("install_package", tools.install_package, "在 Sandboxie 中使用 uv 安装 Python 第三方库。"),
                ]
            )
        return [self._wrap_tool(func, name, description) for name, func, description in candidates]

    @staticmethod
    def _system_message(task_type: str | TaskType) -> str:
        base = (
            "你是 sgents 控制台中的执行助手。请直接完成任务，必要时使用提供的工具。"
            "所有文件操作都被限制在工作区内，不要尝试访问工作区以外的路径。"
            "完成任务后，用简洁的中文总结你做了什么、结果如何。"
        )
        role_hints = {
            TaskType.WEB_SCRAPING: "你擅长抓取网页、解析 HTML 与整理信息。优先尝试 requests/httpx，必要时安装依赖。",
            TaskType.DATA_PROCESSING: "你擅长用 Python 处理数据、清洗、统计与生成报告。",
            TaskType.FILE_OPERATIONS: "你擅长在工作区内读写文件、整理目录结构。",
            TaskType.SYSTEM_COMMAND: "你擅长通过命令完成系统级任务，执行前确认命令安全。",
            TaskType.MULTI_AGENT: "你会与其他 Agent 协作，先给出方案再执行并审查。",
        }
        hint = role_hints.get(task_type, "")
        return (base + "\n" + hint).strip()

    async def run(
        self,
        task: str,
        task_type: str | TaskType = TaskType.FILE_OPERATIONS,
        system_message: str | None = None,
    ) -> TaskRunResult:
        """执行一次任务，返回最终结果。"""
        from autogen_agentchat.agents import AssistantAgent
        from autogen_agentchat.conditions import FunctionalTermination, MaxMessageTermination
        from autogen_agentchat.teams import RoundRobinGroupChat

        tools = self._make_tools()
        if task_type == TaskType.SYSTEM_COMMAND and not self.atomic_tools.command_execution_available:
            raise AgentRunError(
                "安全命令执行不可用：请启用 Sandboxie，并确认 sandbox_path 下存在 Start.exe。"
            )

        model_client = self._build_model_client()
        is_multi_agent = task_type == TaskType.MULTI_AGENT

        try:
            if is_multi_agent:
                coder = AssistantAgent(
                    name="Coder",
                    model_client=model_client,
                    tools=tools,
                    system_message="你是 Coder，负责制定方案并使用工具完成任务。完成后输出最终结果。",
                )
                reviewer = AssistantAgent(
                    name="Reviewer",
                    model_client=model_client,
                    system_message=(
                        "你是 Reviewer，负责审查 Coder 的工作是否满足任务要求。"
                        "如果没有问题，只回复 APPROVE；否则给出明确的修改意见。"
                    ),
                )
                approval = FunctionalTermination(_has_review_approval)
                team = RoundRobinGroupChat(
                    participants=[coder, reviewer],
                    termination_condition=(
                        approval | MaxMessageTermination(max_messages=self.max_turns)
                    ),
                )
                result = await team.run(task=task)
            else:
                agent = AssistantAgent(
                    name="sgents-agent",
                    model_client=model_client,
                    tools=tools,
                    system_message=system_message or self._system_message(task_type),
                )
                result = await agent.run(task=task)

            messages = list(getattr(result, "messages", []) or [])
            approved = not is_multi_agent or _has_review_approval(messages)
            output_messages = messages
            if is_multi_agent and approved:
                output_messages = [
                    message
                    for message in messages
                    if getattr(message, "source", None) == "Coder"
                ]
            output = (
                _extract_text(output_messages)
                or "任务已执行，但没有返回可展示的文本结果。"
            )
            return TaskRunResult(
                output=output,
                messages=messages,
                stop_reason=getattr(result, "stop_reason", None),
                success=approved,
            )
        finally:
            await model_client.close()


class TaskHistory:
    """把任务记录保存到工作区内的 JSON 文件。"""

    def __init__(self, config: ConfigManager | None = None) -> None:
        self.config = config or config_manager
        workspace = Path(str(self.config.get("workspace", "./workspace")))
        self.workspace = workspace.resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.history_dir = self.workspace / ".sgents"
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self.history_file = self.history_dir / "history.json"

    def list(self) -> list[TaskRecord]:
        if not self.history_file.exists():
            return []
        try:
            data = json.loads(self.history_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
        records: list[TaskRecord] = []
        for item in data:
            try:
                records.append(
                    TaskRecord(
                        task_type=str(item.get("task_type", "")),
                        description=str(item.get("description", "")),
                        output=str(item.get("output", "")),
                        success=bool(item.get("success", True)),
                        timestamp=str(item.get("timestamp", "")),
                    )
                )
            except Exception:
                continue
        return records

    def add(self, record: TaskRecord) -> None:
        records = self.list()
        records.append(record)
        self._save(records)

    def clear(self) -> None:
        self._save([])

    def _save(self, records: list[TaskRecord]) -> None:
        data = [asdict(record) for record in records]
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self.history_file.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def configure_api_key(api_key: str, username: str = "default") -> bool:
    """便捷函数：向系统凭据管理器保存 API Key。"""
    return APIKeyManager().set_api_key(api_key, username)


def run_task(
    task: str,
    task_type: str | TaskType = TaskType.FILE_OPERATIONS,
    system_message: str | None = None,
) -> TaskRunResult:
    """同步便捷函数：内部使用 asyncio.run 执行任务。"""
    runner = AgentRunner()
    return asyncio.run(runner.run(task, task_type=task_type, system_message=system_message))
