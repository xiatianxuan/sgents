#!/usr/bin/env python3
"""
AutoGen Agent CLI - 主界面。

连接 core 运行时，提供交互式菜单：执行任务、历史记录、工作区浏览、
Agent 状态与配置管理。
"""

import asyncio
from datetime import datetime

import questionary
from rich.align import Align
from rich.box import DOUBLE
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .._api_key_tools import APIKeyError, APIKeyManager
from .._atomic_tools import AtomicTools
from .._save_config import config_manager
from ..core import AgentRunner, TaskHistory, TaskRecord, TaskType

console = Console()

PRIMARY = "cyan"
SUCCESS = "green"
WARNING = "yellow"
ERROR = "red"

menu_style = questionary.Style(
    [
        ("qmark", "fg:#00ffff bold"),
        ("question", "bold"),
        ("answer", "fg:#00ffff bold"),
        ("pointer", "fg:#00ffff bold"),
        ("highlighted", "fg:#00ffff bold"),
        ("selected", "fg:#00ff00"),
    ]
)

LOGO_ART = r"""
  ╔═══════════════════════════════════════╗
  ║   [#787DFF]SGENTS[/]   AutoGen Agent 控制台   ║
  ╚═══════════════════════════════════════╝
"""


def show_banner():
    """显示启动横幅。"""
    console.clear()
    console.print()

    panel = Panel(
        Align.center(LOGO_ART),
        title=f"[bold {PRIMARY}]sgents 控制台[/bold {PRIMARY}]",
        subtitle="[dim]使用上下键选择，Enter 确认[/dim]",
        border_style=PRIMARY,
        padding=(1, 4),
        width=80,
    )
    console.print(panel)
    console.print()


def show_status_bar(agent_status="就绪", sandbox_status=None, task_count=0):
    """显示状态栏。"""
    if sandbox_status is None:
        sandbox_status = "启用" if config_manager.get("sandbox_enabled", True) else "关闭"
    current_time = datetime.now().strftime("%H:%M")
    status_text = (
        f"Agent: {agent_status} | 沙箱：{sandbox_status} | "
        f"任务：[{SUCCESS}]{task_count}[/{SUCCESS}] | "
        f"时间：[{SUCCESS}]{current_time}[/{SUCCESS}]"
    )
    console.print(
        Panel(status_text, box=DOUBLE, title="Agent 状态", border_style="#5887FF")
    )
    console.print()


def show_agent_status():
    """显示 Agent 团队状态。"""
    username = str(config_manager.get("api_key_username") or "default")
    api_keys = APIKeyManager()
    has_key = False
    try:
        has_key = api_keys.has_api_key(username)
    except APIKeyError:
        has_key = False

    ready = "已配置" if has_key else "未配置"
    table = Table(
        title="Agent 团队状态", border_style=PRIMARY, header_style=f"bold {PRIMARY}"
    )
    table.add_column("Agent", style=PRIMARY, no_wrap=True)
    table.add_column("角色", style="magenta")
    table.add_column("状态", style=SUCCESS if has_key else ERROR)
    table.add_column("工具", justify="right")

    table.add_row("Coder", "代码编写", ready, "3")
    table.add_row("Reviewer", "代码审查", ready, "2")
    table.add_row("Executor", "任务执行", ready, "4")
    table.add_row("Manager", "协调整合", ready, "1")

    console.print(table)
    workspace = config_manager.to_config().workspace
    model = str(config_manager.get("model") or "gpt-4o-mini")
    console.print(
        f"[dim]模型：{model} | API Key：{ready} | 工作区：{workspace}[/dim]"
    )
    console.print()


def main_menu():
    """主菜单。"""
    return questionary.select(
        "请选择操作:",
        choices=[
            "执行新任务",
            "查看历史任务",
            "浏览工作区",
            "Agent 团队状态",
            "配置设置",
            "退出",
        ],
        style=menu_style,
        use_arrow_keys=True,
    ).ask()


def task_type_menu():
    """任务类型子菜单。"""
    return questionary.select(
        "选择任务类型:",
        choices=[
            TaskType.WEB_SCRAPING,
            TaskType.DATA_PROCESSING,
            TaskType.FILE_OPERATIONS,
            TaskType.SYSTEM_COMMAND,
            TaskType.MULTI_AGENT,
            "返回",
        ],
        style=menu_style,
    ).ask()


def input_task_description():
    """输入任务描述。"""
    return questionary.text("请输入任务描述:", style=menu_style).ask()


def confirm_return(message="按 Enter 返回"):
    """确认返回。"""
    return questionary.confirm(message).ask()


def run_new_task():
    """执行新任务。返回是否实际发起了一次执行。"""
    task_type = task_type_menu()
    if not task_type or task_type == "返回":
        return False

    task_desc = input_task_description()
    if not task_desc or not task_desc.strip():
        return False
    task_desc = task_desc.strip()

    runner = AgentRunner()
    history = TaskHistory()
    console.print()
    console.print(f"[bold {PRIMARY}]任务：[/bold {PRIMARY}] {task_desc}")
    console.print(f"[dim]类型：{task_type}[/dim]")

    try:
        with console.status("[cyan]Agent 正在执行...[/cyan]", spinner="dots"):
            result = asyncio.run(runner.run(task_desc, task_type))
        result_style = SUCCESS if result.success else WARNING
        result_title = "执行结果" if result.success else "任务未通过审查"
        console.print(
            Panel(result.output, title=result_title, border_style=result_style)
        )
        history.add(
            TaskRecord(
                task_type=task_type,
                description=task_desc,
                output=result.output,
                success=result.success,
            )
        )
    except APIKeyError as exc:
        console.print(Panel(str(exc), title="缺少 API Key", border_style=ERROR))
        history.add(
            TaskRecord(
                task_type=task_type,
                description=task_desc,
                output=str(exc),
                success=False,
            )
        )
    except Exception as exc:
        console.print(Panel(str(exc), title="执行失败", border_style=ERROR))
        history.add(
            TaskRecord(
                task_type=task_type,
                description=task_desc,
                output=str(exc),
                success=False,
            )
        )

    confirm_return()
    return True


def show_history():
    """查看历史任务。"""
    records = TaskHistory().list()
    if not records:
        console.print(f"\n[{WARNING}]暂无历史任务。[/{WARNING}]\n")
        confirm_return()
        return

    table = Table(title="历史任务", border_style=PRIMARY, header_style=f"bold {PRIMARY}")
    table.add_column("时间", style="dim", no_wrap=True)
    table.add_column("类型", style=PRIMARY)
    table.add_column("任务", style="white", overflow="fold")
    table.add_column("结果", style=SUCCESS)
    table.add_column("摘要", style="white", overflow="fold")

    for record in records:
        summary = record.output.splitlines()[0] if record.output else ""
        if len(summary) > 60:
            summary = summary[:60] + "..."
        table.add_row(
            record.timestamp,
            record.task_type,
            record.description[:40],
            "成功" if record.success else "失败",
            summary,
        )

    console.print(table)
    console.print()
    confirm_return()


def browse_workspace():
    """浏览工作区。"""
    tools = AtomicTools(config_manager.to_config())
    with console.status("[cyan]正在读取工作区...[/cyan]", spinner="dots"):
        listing = asyncio.run(tools.list_files("./"))

    workspace = tools.config.workspace
    console.print(f"[bold {PRIMARY}]工作区：[/bold {PRIMARY}] {workspace}")
    console.print(Panel(listing or "目录为空。", title="工作区内容", border_style=PRIMARY))
    console.print()
    confirm_return()


def config_settings():
    """配置设置子菜单。"""
    username = str(config_manager.get("api_key_username") or "default")

    while True:
        choice = questionary.select(
            "配置设置:",
            choices=[
                "查看当前配置",
                "设置 API Key",
                "删除 API Key",
                "修改模型",
                "修改 Base URL",
                "修改工作区",
                "切换沙箱",
                "重置配置",
                "返回",
            ],
            style=menu_style,
            use_arrow_keys=True,
        ).ask()

        if choice is None or choice == "返回":
            break

        if choice == "查看当前配置":
            console.print(Panel(config_manager.show(), title="当前配置", border_style=PRIMARY))
            console.print()
            confirm_return()

        elif choice == "设置 API Key":
            api_key = questionary.password(
                "请输入 API Key（输入不会回显）:", style=menu_style
            ).ask()
            if api_key and api_key.strip():
                try:
                    APIKeyManager().set_api_key(api_key, username)
                    console.print(f"\n[{SUCCESS}] API Key 已保存（用户：{username}）。[/{SUCCESS}]\n")
                except APIKeyError as exc:
                    console.print(f"\n[{ERROR}] {exc}[/{ERROR}]\n")
            confirm_return()

        elif choice == "删除 API Key":
            if questionary.confirm("确认删除已保存的 API Key？", default=False).ask():
                APIKeyManager().delete_api_key(username)
                console.print(f"\n[{SUCCESS}] 已删除 API Key。[/{SUCCESS}]\n")
            confirm_return()

        elif choice == "修改模型":
            current = str(config_manager.get("model") or "gpt-4o-mini")
            value = questionary.text("模型名称:", default=current, style=menu_style).ask()
            if value is not None:
                config_manager.set("model", value.strip() or "gpt-4o-mini")
                console.print(f"\n[{SUCCESS}] 模型已更新。[/{SUCCESS}]\n")
            confirm_return()

        elif choice == "修改 Base URL":
            current = str(config_manager.get("base_url") or "")
            value = questionary.text(
                "Base URL（留空使用 OpenAI 默认地址）:",
                default=current,
                style=menu_style,
            ).ask()
            if value is not None:
                config_manager.set("base_url", value.strip())
                console.print(f"\n[{SUCCESS}] Base URL 已更新。[/{SUCCESS}]\n")
            confirm_return()

        elif choice == "修改工作区":
            current = str(config_manager.get("workspace") or "./workspace")
            value = questionary.text("工作区路径:", default=current, style=menu_style).ask()
            if value is not None and value.strip():
                config_manager.set("workspace", value.strip())
                console.print(f"\n[{SUCCESS}] 工作区已更新。[/{SUCCESS}]\n")
            confirm_return()

        elif choice == "切换沙箱":
            current = bool(config_manager.get("sandbox_enabled", True))
            value = questionary.confirm(
                "启用 Sandboxie 沙箱？关闭后 Agent 将不能执行系统命令。",
                default=current,
            ).ask()
            if value is not None:
                config_manager.set("sandbox_enabled", value)
                console.print(f"\n[{SUCCESS}] 沙箱设置已更新。[/{SUCCESS}]\n")
            confirm_return()

        elif choice == "重置配置":
            if questionary.confirm("确认恢复默认配置？此操作会覆盖当前配置。", default=False).ask():
                config_manager.reset()
                console.print(f"\n[{SUCCESS}] 已恢复默认配置。[/{SUCCESS}]\n")
            confirm_return()


def main():
    """主程序循环。"""
    task_count = 0

    while True:
        try:
            show_banner()
            show_status_bar(task_count=task_count)

            action = main_menu()

            if action is None or action == "退出":
                console.print(f"\n[{PRIMARY}]再见！[/{PRIMARY}]\n")
                break

            if action == "执行新任务":
                if run_new_task():
                    task_count += 1

            elif action == "查看历史任务":
                show_history()

            elif action == "浏览工作区":
                browse_workspace()

            elif action == "Agent 团队状态":
                show_agent_status()
                confirm_return()

            elif action == "配置设置":
                config_settings()

        except KeyboardInterrupt:
            console.print(f"\n\n[{WARNING}]用户中断 (Ctrl+C)[/{WARNING}]\n")
            continue
        except Exception as exc:
            console.print(f"\n[{ERROR}]错误：{exc}[/{ERROR}]\n")
            confirm_return()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        console.print(f"\n\n[{PRIMARY}]已退出[/{PRIMARY}]\n")
