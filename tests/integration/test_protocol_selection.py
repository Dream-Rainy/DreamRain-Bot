import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(("adapters", "bots", "expected"), [
    (["qq"], [{"id": "test", "secret": "test"}], ["QQ"]),
    (["onebot.v11"], [{"id": "test", "secret": "test"}], ["OneBot V11"]),
    (None, [{"id": "test", "secret": "test"}], ["OneBot V11", "QQ"]),
    (None, [], ["OneBot V11"]),
])
def test_registration_exposes_only_the_selected_protocols(tmp_path, adapters, bots, expected):
    env = dict(os.environ, PYTHONPATH=str(ROOT), QQ_BOTS=json.dumps(bots), DRIVER="~fastapi+~httpx+~websockets")
    env.pop("BOT_ADAPTERS", None)
    if adapters is not None:
        env["BOT_ADAPTERS"] = json.dumps(adapters)
    script = """
import json
import nonebot
from src.bootstrap import register_configured_adapters
nonebot.init()
register_configured_adapters(nonebot.get_driver())
print(json.dumps(sorted(nonebot.get_adapters())))
"""

    result = subprocess.run([sys.executable, "-c", script], env=env, cwd=tmp_path,
                            capture_output=True, text=True, timeout=30)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[-1]) == expected


def test_official_only_requires_a_configured_application(tmp_path):
    env = dict(os.environ, PYTHONPATH=str(ROOT), BOT_ADAPTERS='["qq"]', QQ_BOTS="[]",
               DRIVER="~fastapi+~httpx")
    script = """
import nonebot
from src.bootstrap import register_configured_adapters
nonebot.init()
register_configured_adapters(nonebot.get_driver())
"""

    result = subprocess.run([sys.executable, "-c", script], env=env, cwd=tmp_path,
                            capture_output=True, text=True, timeout=30)

    assert result.returncode != 0
    assert "QQ_BOTS" in result.stderr
