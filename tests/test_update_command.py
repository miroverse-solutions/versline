import os
from types import SimpleNamespace
from unittest.mock import Mock

from versline.commands import setup


def test_windows_update_launches_installer_outside_the_installation(tmp_path, monkeypatch):
    install = tmp_path / "AppData" / "Local" / "Versline" / "bridge"
    install.mkdir(parents=True)
    monkeypatch.chdir(install)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(setup, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(setup, "__version__", "1.0.0")
    monkeypatch.setattr(setup, "_latest_release", lambda **_: {"tag": "v1.1.0", "wheel_url": "example.whl"})
    popen = Mock()
    monkeypatch.setattr(setup, "subprocess", SimpleNamespace(Popen=popen, CREATE_NEW_CONSOLE=16))

    setup.update_command()

    popen.assert_called_once()
    assert popen.call_args.kwargs["cwd"] == tmp_path
    assert f"Wait-Process -Id {os.getpid()} " in popen.call_args.args[0][-1]
