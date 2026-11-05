"""本 fork 沒有發布 image，升級檢查預設不可把使用者導向上游 image。"""

from src.modules.administration import update_checker


def _fail_if_called(*_args, **_kwargs):
    raise AssertionError("預設關閉時不應查詢 Docker Registry")


def test_update_check_is_disabled_by_default_without_network(monkeypatch):
    monkeypatch.delenv("UPDATE_CHECK_DISABLE", raising=False)
    monkeypatch.setattr(update_checker, "_fetch_latest_docker_tag", _fail_if_called)

    result = update_checker.check_update("0.0.1")

    assert result["enabled"] is False
    assert result["update_available"] is False
    assert result["latest_version"] is None


def test_update_check_can_be_reenabled_with_env(monkeypatch):
    monkeypatch.setenv("UPDATE_CHECK_DISABLE", "0")
    monkeypatch.setitem(update_checker._CACHE, "ts", 0)
    monkeypatch.setitem(update_checker._CACHE, "latest_version", None)
    monkeypatch.setitem(update_checker._CACHE, "error", None)
    monkeypatch.setattr(
        update_checker,
        "_fetch_latest_docker_tag",
        lambda _repo, proxy=None: ("9.9.9", "https://example.test/tags", None),
    )

    result = update_checker.check_update("0.0.1")

    assert result["enabled"] is True
    assert result["update_available"] is True
