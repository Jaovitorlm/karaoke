"""Limite diário do MVSEP não pode marcar as variantes grátis como "só premium"."""
import pytest

from app import mvsep, settings

LIMIT = ("You have reached the limit of separations for today. Please try again tomorrow "
         "or consider signing up for a premium account.")


class Resp:
    status_code = 200
    text = ""

    def __init__(self, msg):
        self.msg = msg

    def json(self):
        return {"success": False, "data": {"message": self.msg}}


@pytest.mark.parametrize("msg, learned", [(LIMIT, 0), ("Only for premium users", 5)])
def test_limit_is_not_premium_only(monkeypatch, tmp_path, msg, learned):
    f = tmp_path / "a.flac"
    f.write_bytes(b"x")
    seen = []
    monkeypatch.setattr(mvsep.requests, "post", lambda *a, **k: Resp(msg))
    monkeypatch.setattr(settings, "load_raw", lambda: {})
    monkeypatch.setattr(settings, "remember_premium_only", seen.append)
    with pytest.raises(mvsep.MvsepError):
        mvsep.create_best("t", f, mvsep.VOCALS_VARIANTS)
    assert len(seen) == learned
