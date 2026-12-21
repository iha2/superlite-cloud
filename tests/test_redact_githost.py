from slcloud.adapters import redact
from slcloud.capture import _OPEN_KEY, Capture


def make(secrets=()):
    ev, now = [], [0.0]
    return Capture("t_1", lambda *a: ev.append(a), list(secrets), lambda: now[0]), ev


PAT = "github_pat_11ABCDEFG0123456789_abcHFOu"


def _no_leak(out, tok, last4):
    assert tok not in out
    body = tok[:-4]
    for i in range(len(body) - 4):
        assert body[i:i + 5] not in out.replace("github_pat_", "")
    assert f"***{last4}" in out


def test_github_pat():
    assert redact(f"tok {PAT} done") == "tok ***HFOu done"
    _no_leak(redact(f"tok {PAT} done"), PAT, "HFOu")


def test_gho():
    assert redact("x gho_AbCdEf123456 y") == "x ***3456 y"


def test_ghu():
    assert redact("x ghu_AbCdEf123456 y") == "x ***3456 y"


def test_ghs():
    assert redact("x ghs_AbCdEf123456 y") == "x ***3456 y"


def test_ghr():
    assert redact("x ghr_AbCdEf123456 y") == "x ***3456 y"


def test_echo_gh_token():
    tok = "gho_Zq8Xw3Lm9Pv2Rt5YuHFOu"
    out = redact(f"$ echo $GH_TOKEN\n{tok}\n")
    assert out == "$ echo $GH_TOKEN\n***HFOu\n"
    _no_leak(out, tok, "HFOu")


def test_git_error_with_token():
    tok = "ghs_Zq8Xw3Lm9Pv2Rt5YuHFOu"
    out = redact(f"fatal: unable to access 'https://x-access-token:{tok}@github.com/o/r.git/'")
    _no_leak(out, tok, "HFOu")


def test_ghp_still():
    assert redact("x ghp_AbCdEf1234567890abcd y") == "x [redacted] y"


def test_short_github_token_body_not_matched():
    # Fewer than 8 body characters after the prefix is not treated as a token.
    assert redact("x gho_short y") == "x gho_short y"


def test_capture_open_key_matches_github_pat():
    assert _OPEN_KEY.search("tok github_pat_11AB") is not None
    assert _OPEN_KEY.search("tok gho_AbCd") is not None
    c, ev = make()
    for chunk in ("tok github_pat_11ABC", "DEFG0123456789_abc done"):
        c.feed({"kind": "text", "text": chunk})
    c.flush()
    text = "".join(e[2]["text"] for e in ev)
    assert "11ABCDEFG" not in text and "0123456789" not in text
    assert "***" in text and "done" in text


def test_capture_split_token_shows_last4():
    tok = "gho_Zq8Xw3Lm9Pv2Rt5YuHFOu"
    c, ev = make()
    for chunk in ("$ echo ", tok[:9], tok[9:], "\ndone"):
        c.feed({"kind": "text", "text": chunk})
    c.flush()
    text = "".join(e[2]["text"] for e in ev)
    assert tok not in text and "Zq8Xw3Lm" not in text and "9Pv2Rt5Yu" not in text
    assert "***HFOu" in text and "done" in text
