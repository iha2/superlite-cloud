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


ATATT = "ATATTsynthetic0abcdefghijklmnopqrstu=Z9Q8W7E6"


def test_atatt_last4():
    out = redact("token ATATTsynthetic0abcdefghijklmnopqrstu=Z9Q8W7E6 end")
    assert out == "token ***W7E6 end"
    _no_leak(out, ATATT, "W7E6")


def test_atatt_split_chunk_capture():
    # Every two-chunk split of the token must hide the body and keep the last 4.
    for split in range(1, len(ATATT)):
        c, ev = make()
        for chunk in ("tok " + ATATT[:split], ATATT[split:] + " done"):
            c.feed({"kind": "text", "text": chunk})
        c.flush()
        text = "".join(e[2]["text"] for e in ev)
        assert ATATT not in text, split
        assert "***W7E6" in text and "done" in text, split
        body = ATATT[5:-4]
        assert all(body[i:i + 5] not in text for i in range(len(body) - 4)), split


def test_echo_bkt_token():
    out = redact(f"$ echo $BKT_TOKEN\n{ATATT}\n")
    assert out == "$ echo $BKT_TOKEN\n***W7E6\n"
    _no_leak(out, ATATT, "W7E6")


def test_no_5char_run_of_atatt_body():
    body = ATATT[5:]
    out = redact(f"x {ATATT} y")
    assert all(body[i:i + 5] not in out for i in range(len(body) - 4))
    c, ev = make()
    for chunk in (ATATT[:3], ATATT[3:12], ATATT[12:]):
        c.feed({"kind": "text", "text": chunk})
    c.flush()
    text = "".join(e[2]["text"] for e in ev)
    assert all(body[i:i + 5] not in text for i in range(len(body) - 4))


def test_github_rules_unchanged():
    assert redact(f"tok {PAT} done") == "tok ***HFOu done"
    assert redact("x gho_AbCdEf123456 y") == "x ***3456 y"
    assert redact("x ghp_AbCdEf1234567890abcd y") == "x [redacted] y"
    assert redact("x sk-AbCdEf1234567890abcd y") == "x [redacted] y"
    assert _OPEN_KEY.search("tok ATATT3xF") is not None
