from unittest import mock

import pytest

from pia import cli
from pia.graphs.monitor import RUN_TYPES


def test_run_types_match_monitor():
    assert cli.RUN_TYPES == RUN_TYPES


@pytest.mark.parametrize(
    ("argv", "target", "kwargs"),
    [
        (["monitor"], "pia.run_once.run_once", {"run_type": "manual", "notify": True, "show": False}),
        (
            ["monitor", "--run-type", "midday", "--quiet", "--print"],
            "pia.run_once.run_once",
            {"run_type": "midday", "notify": False, "show": True},
        ),
    ],
)
def test_monitor_command(argv, target, kwargs):
    with mock.patch(target, new=mock.AsyncMock(return_value=0)) as run, pytest.raises(SystemExit) as exit_:
        cli.main(argv)
    run.assert_awaited_once_with(**kwargs)
    assert exit_.value.code == 0


@pytest.mark.parametrize(
    ("argv", "args", "kwargs"),
    [
        (["ask", "Should I buy ASML?"], ("Should I buy ASML?",), {"brief": False}),
        (["ask", "--brief"], (None,), {"brief": True}),
        (["ask"], (None,), {"brief": False}),
    ],
)
def test_ask_command(argv, args, kwargs):
    with mock.patch("pia.run_advisor.run") as run, pytest.raises(SystemExit):
        cli.main(argv)
    run.assert_called_once_with(*args, **kwargs)


def test_ask_rejects_question_and_brief():
    with pytest.raises(SystemExit) as exit_:
        cli.main(["ask", "x", "--brief"])
    assert exit_.value.code == 2


def test_bot_exit_code_passes_through():
    with mock.patch("pia.bot.app.run_bot", return_value=1), pytest.raises(SystemExit) as exit_:
        cli.main(["bot"])
    assert exit_.value.code == 1


def test_web_and_console_dispatch():
    with mock.patch("pia.web.app.serve") as serve, pytest.raises(SystemExit):
        cli.main(["web"])
    serve.assert_called_once_with()
    with mock.patch("pia.console.run") as run, pytest.raises(SystemExit):
        cli.main(["console"])
    run.assert_called_once_with()


def test_command_is_required(capsys):
    with pytest.raises(SystemExit) as exit_:
        cli.main([])
    assert exit_.value.code == 2
