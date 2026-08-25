"""Agent 核心运行时的回归测试。"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

from autogen_agentchat.messages import TextMessage

from sgents.core import AgentRunError, AgentRunner, DEFAULT_COMPATIBLE_MODEL_INFO


class FakeConfig:
    """测试用的最小配置替身。"""

    def __init__(self, **values: Any) -> None:
        self.values = values

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)


class FakeAPIKeys:
    """测试用的 API Key 管理器替身。"""

    def get_api_key(self, username: str = "default") -> str:
        return "test-key"


class ModelClientConfigurationTests(unittest.TestCase):
    """模型客户端配置行为的测试。"""

    def test_custom_base_url_gets_default_model_info(self) -> None:
        """自定义 base_url 且未配置 model_info 时使用保守默认能力。"""
        runner = AgentRunner(
            config=FakeConfig(
                model="custom-model",
                base_url="http://localhost:11434/v1",
                model_info=None,
            ),
            api_keys=FakeAPIKeys(),
        )

        with patch(
            "autogen_ext.models.openai.OpenAIChatCompletionClient"
        ) as client_type:
            runner._build_model_client()

        kwargs = client_type.call_args.kwargs
        self.assertEqual(kwargs["model_info"], DEFAULT_COMPATIBLE_MODEL_INFO)
        self.assertIsNot(kwargs["model_info"], DEFAULT_COMPATIBLE_MODEL_INFO)

    def test_explicit_model_info_is_preserved(self) -> None:
        """显式配置的 model_info 原样传给模型客户端。"""
        model_info = {
            "vision": True,
            "function_calling": True,
            "json_output": True,
            "family": "custom",
            "structured_output": True,
        }
        runner = AgentRunner(
            config=FakeConfig(
                model="custom-model",
                base_url="http://localhost:11434/v1",
                model_info=model_info,
            ),
            api_keys=FakeAPIKeys(),
        )

        with patch(
            "autogen_ext.models.openai.OpenAIChatCompletionClient"
        ) as client_type:
            runner._build_model_client()

        self.assertEqual(client_type.call_args.kwargs["model_info"], model_info)

    def test_invalid_model_info_is_rejected(self) -> None:
        """model_info 类型非法时抛出 AgentRunError。"""
        runner = AgentRunner(
            config=FakeConfig(
                model="custom-model",
                base_url="http://localhost:11434/v1",
                model_info="invalid",
            ),
            api_keys=FakeAPIKeys(),
        )

        with self.assertRaisesRegex(AgentRunError, "model_info"):
            runner._build_model_client()


class AgentLifecycleTests(unittest.IsolatedAsyncioTestCase):
    """Agent 执行生命周期与安全门控的测试。"""

    async def test_command_task_is_blocked_without_sandbox(self) -> None:
        """沙箱不可用时系统命令任务被直接拦截。"""
        runner = AgentRunner(config=FakeConfig(), api_keys=FakeAPIKeys())
        runner._atomic_tools = SimpleNamespace(command_execution_available=False)

        with (
            patch.object(runner, "_make_tools", return_value=[]),
            patch.object(runner, "_build_model_client") as build_client,
        ):
            with self.assertRaisesRegex(AgentRunError, "安全命令执行不可用"):
                await runner.run("执行命令", task_type="系统命令")

        build_client.assert_not_called()

    async def test_approval_stops_team_and_returns_coder_output(self) -> None:
        """Reviewer 审批后团队终止并返回 Coder 输出。"""
        runner = AgentRunner(config=FakeConfig(max_turns=20), api_keys=FakeAPIKeys())
        model_client = SimpleNamespace(close=AsyncMock())
        messages = [
            TextMessage(content="任务结果", source="Coder"),
            TextMessage(content="APPROVE", source="Reviewer"),
        ]
        team_result = SimpleNamespace(
            messages=messages,
            stop_reason="Functional termination condition met",
        )

        with (
            patch.object(runner, "_build_model_client", return_value=model_client),
            patch.object(runner, "_make_tools", return_value=[]),
            patch("autogen_agentchat.agents.AssistantAgent"),
            patch("autogen_agentchat.teams.RoundRobinGroupChat") as team_type,
        ):
            team_type.return_value.run = AsyncMock(return_value=team_result)
            result = await runner.run("完成任务", task_type="多 Agent 协作")

        termination = team_type.call_args.kwargs["termination_condition"]
        stop_message = await termination([messages[-1]])
        self.assertIsNotNone(stop_message)
        self.assertTrue(result.success)
        self.assertEqual(result.output, "任务结果")
        model_client.close.assert_awaited_once()

    async def test_unapproved_team_result_is_not_successful(self) -> None:
        """未获审批的团队结果不标记为成功。"""
        runner = AgentRunner(config=FakeConfig(max_turns=2), api_keys=FakeAPIKeys())
        model_client = SimpleNamespace(close=AsyncMock())
        team_result = SimpleNamespace(
            messages=[
                TextMessage(content="初稿", source="Coder"),
                TextMessage(content="仍需修改", source="Reviewer"),
            ],
            stop_reason="Maximum number of messages reached",
        )

        with (
            patch.object(runner, "_build_model_client", return_value=model_client),
            patch.object(runner, "_make_tools", return_value=[]),
            patch("autogen_agentchat.agents.AssistantAgent"),
            patch("autogen_agentchat.teams.RoundRobinGroupChat") as team_type,
        ):
            team_type.return_value.run = AsyncMock(return_value=team_result)
            result = await runner.run("完成任务", task_type="多 Agent 协作")

        self.assertFalse(result.success)
        self.assertEqual(result.output, "仍需修改")
        model_client.close.assert_awaited_once()

    async def test_model_client_closes_when_agent_fails(self) -> None:
        """Agent 执行异常时模型客户端被正确关闭。"""
        runner = AgentRunner(config=FakeConfig(), api_keys=FakeAPIKeys())
        model_client = SimpleNamespace(close=AsyncMock())
        agent = Mock()
        agent.run = AsyncMock(side_effect=RuntimeError("request failed"))

        with (
            patch.object(runner, "_build_model_client", return_value=model_client),
            patch.object(runner, "_make_tools", return_value=[]),
            patch("autogen_agentchat.agents.AssistantAgent", return_value=agent),
        ):
            with self.assertRaisesRegex(RuntimeError, "request failed"):
                await runner.run("完成任务")

        model_client.close.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
