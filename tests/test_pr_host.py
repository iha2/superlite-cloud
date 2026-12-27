"""Draft, reuse, failure and read_pr behaviour of the pull request module, against a fake host."""
from datetime import datetime, timezone

import pytest

from slcloud.errors import Rejected
from slcloud.githost_types import RunCred
from slcloud.pullrequest import PRError, hand_off, read_pr

GH = RunCred("github", "gho_secret1234", "ada-l", "Ada", "x-access-token", "a@x.io")
BB = RunCred("bitbucket", "ATATT3xsecret1234", "ada", "Ada", "x-bitbucket-api-token-auth", "ada@atl.io")
URL, BBURL = "https://github.com/o/r", "https://bitbucket.org/ws/r"
BR = "superlite/sessions/s1"
API, BBAPI = "https://api.github.com/repos/o/r", "https://api.bitbucket.org/2.0/repositories/ws/r"
NEW = {"html_url": "https://github.com/o/r/pull/7", "number": 7}
BBNEW = {"links": {"html": {"href": "https://bitbucket.org/ws/r/pull-requests/5"}}, "id": 5}
GAPS = ["no final review", "tests are older than the last change"]


class Host:
    """routes: (method, url substring) -> (status, data), a list used in turn, or a callable(url)."""
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, body))
        for (m, part), out in self.routes.items():
            if m == method and part in url:
                if isinstance(out, list):
                    return out.pop(0) if len(out) > 1 else out[0]
                return out(url) if callable(out) else out
        raise AssertionError(f"unexpected {method} {url}")

    def bodies(self, method):
        return [b for m, _, b in self.calls if m == method]


def go(http, cred=GH, host="github", url=URL, gaps=(), base="main"):
    return hand_off(cred, host, "ada", url, BR, base, True, "", http, gaps=gaps)


def gh_host(found=(), post=(201, NEW), graphql=(200, {"data": {}})):
    return Host({("POST", "/graphql"): graphql, ("POST", "/pulls"): post, ("GET", "/pulls?"): (200, list(found))})


def bb_host(found=(), post=(201, BBNEW), put=(200, {})):
    return Host({("PUT", "/pullrequests/"): put, ("POST", "/pullrequests"): post,
                 ("GET", "/pullrequests?"): (200, {"values": list(found)})})


def test_403_is_failed_with_reason():
    detail = {"message": "Resource not accessible gho_secret1234", "errors": [{"message": "no write " + "x" * 400}]}
    out = go(gh_host(post=(403, detail)))
    assert out.pr is None and out.draft is False
    assert out.events == [("notice", {"text": "Pushed as ada, but opening the PR failed (HTTP 403)."})]
    assert "HTTP 403" in out.failed and "Resource not accessible ***1234" in out.failed
    assert "gho_secret1234" not in out.failed and "x" * 201 not in out.failed
    assert out.failed.endswith("Fix the token in Settings \u2192 Git hosts, then nudge this run.")


def test_every_no_pr_case_is_failed():
    assert go(gh_host(), cred=None).failed.endswith("Then nudge this run.")
    assert go(gh_host(), host="gitlab").failed
    refused = hand_off(GH, "github", "ada", URL, BR, "main", False, "denied gho_secret1234", gh_host())
    assert "denied ***1234" in refused.failed and "gho_secret1234" not in refused.failed

    def down(*a):
        raise Rejected("cannot reach api.github.com")
    assert "cannot reach api.github.com" in go(down).failed


def test_success_is_not_failed():
    out = go(gh_host())
    assert (out.failed, out.draft, out.pr.number) == (None, False, 7)


def test_draft_and_body_name_the_gaps():
    for http, cred, host, url, key in ((gh_host(), GH, "github", URL, "body"),
                                       (bb_host(), BB, "bitbucket", BBURL, "description")):
        out = go(http, cred, host, url, gaps=GAPS)
        body = http.bodies("POST")[0]
        assert body["draft"] is True and body["title"] == f"superlite: {BR}"
        assert all(f"- {g}" in body[key] for g in GAPS)
        assert out.draft is True and out.failed is None


def test_no_gaps_no_draft():
    http = gh_host()
    go(http)
    assert "draft" not in http.bodies("POST")[0]


def test_drafts_unavailable_opens_not_finished_title():
    no = (422, {"message": "Validation Failed",
                "errors": [{"message": "Draft pull requests are not supported in this repository."}]})
    http = gh_host(post=[no, (201, NEW)])
    out = go(http, gaps=GAPS)
    second = http.bodies("POST")[1]
    assert second["title"] == f"Not finished: superlite: {BR}" and "draft" not in second
    assert "- no final review" in second["body"]
    assert out.failed is None and out.draft is False and out.pr.number == 7


def test_reused_draft_marked_ready():
    http = gh_host(found=[{**NEW, "draft": True, "node_id": "PR_abc", "title": "t"}])
    out = go(http)
    (body,) = http.bodies("POST")
    assert http.calls[-1][1] == "https://api.github.com/graphql"
    assert "markPullRequestReadyForReview" in body["query"] and body["variables"] == {"id": "PR_abc"}
    assert out.draft is False and out.failed is None and out.pr.reused

    http = bb_host(found=[{**BBNEW, "draft": True, "title": "t", "source": {"repository": {"full_name": "ws/r"}}}])
    out = go(http, BB, "bitbucket", BBURL)
    assert http.calls[-1] == ("PUT", f"{BBAPI}/pullrequests/5", {"title": "t", "draft": False})
    assert out.draft is False


def test_reused_not_finished_title_is_cleared():
    http = gh_host(found=[{**NEW, "title": "Not finished: superlite: x"}])
    http.routes[("PATCH", "/pulls/7")] = (200, {})
    go(http)
    assert http.bodies("PATCH") == [{"title": "superlite: x"}]


def test_mark_ready_refused_keeps_draft():
    found = [{**NEW, "draft": True, "node_id": "PR_abc"}]
    out = go(gh_host(found=found, graphql=(200, {"errors": [{"message": "not allowed"}]})))
    assert out.draft is True and out.failed is None
    assert out.events[-1][0] == "notice" and "not allowed" in out.events[-1][1]["text"]


def test_reused_draft_with_gaps_stays_draft():
    http = gh_host(found=[{**NEW, "draft": True, "node_id": "PR_abc"}])
    http.routes[("PATCH", "/pulls/7")] = (200, {})
    out = go(http, gaps=GAPS)
    assert out.draft is True and [k for k, _ in out.events] == ["pr"]
    assert not http.bodies("POST")


OLD_BODY = "Opened by superlite-cloud for ada.\n\nNot finished. Missing:\n- an old gap\n\nMy note"
NEW_BODY = ("Opened by superlite-cloud for ada.\n\nMy note\n\nNot finished. Missing:\n"
            "- no final review\n- tests are older than the last change")


def test_reused_ready_pr_with_gaps_goes_back_to_draft():
    for body in (OLD_BODY, OLD_BODY.replace("\n", "\r\n"), NEW_BODY):
        http = gh_host(found=[{**NEW, "draft": False, "node_id": "PR_abc", "title": "t", "body": body}])
        http.routes[("PATCH", "/pulls/7")] = (200, {})
        out = go(http, gaps=GAPS)
        (asked,) = http.bodies("POST")
        assert "convertPullRequestToDraft" in asked["query"] and asked["variables"] == {"id": "PR_abc"}
        assert http.bodies("PATCH") == ([] if body == NEW_BODY else [{"body": NEW_BODY}])
        assert out.draft is True and out.failed is None


def test_reused_pr_that_cannot_be_a_draft_is_titled_not_finished():
    no = (200, {"errors": [{"message": "Draft pull requests are not supported in this repository."}]})
    http = gh_host(found=[{**NEW, "title": "t", "body": "hi"}], graphql=no)
    http.routes[("PATCH", "/pulls/7")] = (200, {})
    out = go(http, gaps=GAPS)
    (patch,) = http.bodies("PATCH")
    assert patch["title"] == "Not finished: t" and patch["body"].startswith("hi\n\nNot finished. Missing:\n- ")
    assert out.draft is False and out.failed is None
    assert out.events[-1][0] == "notice" and "not supported" in out.events[-1][1]["text"]


def test_a_refused_update_of_a_reused_pr_is_a_notice():
    for draft in (True, False):
        http = gh_host(found=[{**NEW, "draft": draft, "node_id": "n", "title": "t", "body": "hi"}])
        http.routes[("PATCH", "/pulls/7")] = (403, {"message": "Resource not accessible"})
        out = go(http, gaps=GAPS)
        assert out.draft is True and out.failed is None and out.pr.number == 7
        assert out.events[-1][0] == "notice" and "Resource not accessible" in out.events[-1][1]["text"]


@pytest.mark.parametrize("put, title", [
    ([(200, {"draft": True})], None),
    ([(200, {"draft": False}), (200, {})], "Not finished: t"),
    ([(400, {"error": {"message": "draft is not supported"}}), (200, {})], "Not finished: t")])
def test_reused_bitbucket_pr_with_gaps(put, title):
    found = {**BBNEW, "title": "t", "description": OLD_BODY, "source": {"repository": {"full_name": "ws/r"}}}
    http = bb_host(found=[found], put=list(put))
    out = go(http, BB, "bitbucket", BBURL, gaps=GAPS)
    sent = http.bodies("PUT")
    assert sent[0] == {"title": "t", "description": NEW_BODY, "draft": True}
    assert sent[1:] == ([] if title is None else [{"title": title, "description": NEW_BODY}])
    assert out.draft is (title is None) and out.failed is None


def test_reused_pr_other_base_kept():
    http = gh_host(found=[{**NEW, "base": {"ref": "develop"}}])
    out = go(http)
    assert out.pr.number == 7 and out.failed is None and not http.bodies("POST")
    assert out.events[0][0] == "pr" and "develop" in out.events[1][1]["text"]


T0 = 1_750_000_000.0


def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def c(i, who, assoc="NONE", body="hi", at=T0 + 5, kind="User", **extra):
    return {"id": i, "user": {"login": who, "type": kind}, "author_association": assoc, "body": body,
            "created_at": iso(at), "html_url": f"u{i}", **extra}


def gh_pr(issue=(), line=(), reviews=(), perms=None, pr=None, checks=(200, {"check_runs": []}),
          statuses=(200, {"statuses": []})):
    perms = perms or {}

    def paged(items):
        def answer(url):
            page = int(url.rsplit("page=", 1)[1].split("&")[0])
            return 200, list(items)[(page - 1) * 100:page * 100]
        return answer

    def permission(url):
        return perms.get(url.split("/collaborators/")[1].split("/")[0], (403, {}))
    return Host({
        ("GET", "/collaborators/"): permission,
        ("GET", "/check-runs"): checks, ("GET", "/status?"): statuses,
        ("GET", "/issues/7/comments"): paged(issue), ("GET", "/pulls/7/comments"): paged(line),
        ("GET", "/pulls/7/reviews"): paged(reviews),
        ("GET", "/pulls/7"): (200, pr or {"state": "open", "merged": False, "head": {"sha": "abc"}}),
    })


def read(http, cred=GH, url=URL, number=7):
    return read_pr(cred, url, number, T0, http)


def test_read_pr_roles():
    who = [c(1, "own", "OWNER"), c(2, "mem", "MEMBER"), c(3, "reader", "MEMBER"), c(4, "col", "COLLABORATOR"),
           c(5, "stranger"), c(6, "hidden", "MEMBER"), c(7, "mem", "MEMBER"), c(8, "ai[bot]", "OWNER", kind="Bot")]
    http = gh_pr(issue=who, perms={"mem": (200, {"permission": "write"}), "reader": (200, {"permission": "read"}),
                                   "col": (200, {"permission": "admin"})})
    got = read(http)["comments"]
    assert [x["may_wake"] for x in got] == [True, True, False, True, False, False, True, False]
    assert [x["bot"] for x in got] == [False] * 7 + [True]
    asked = [u for _, u, _ in http.calls if "/collaborators/" in u]
    assert asked.count(f"{API}/collaborators/mem/permission") == 1 and len(asked) == 4


def test_read_pr_shape_and_reviews():
    old = c(9, "own", "OWNER", at=T0 - 5)

    def review(i, state, body, at=T0 + 9):
        return {"id": i, "user": {"login": "own", "type": "User"}, "author_association": "OWNER", "state": state,
                "body": body, "submitted_at": iso(at), "html_url": f"r{i}"}
    http = gh_pr(issue=[c(1, "own", "OWNER"), old], line=[c(1, "own", "OWNER", body="line")],
                 reviews=[review(1, "APPROVED", ""), review(2, "CHANGES_REQUESTED", ""), review(3, "COMMENTED", "see"),
                          review(4, "COMMENTED", "old", at=T0 - 9), {"id": 5, "state": "PENDING", "body": "x"}])
    out = read(http)
    assert (out["state"], out["head"], out["failed_checks"]) == ("open", "abc", [])
    assert out["comments"][0] == {"id": "comment:1", "url": "u1", "author": "own", "bot": False, "may_wake": True,
                                  "body": "hi", "at": T0 + 5}
    assert [x["id"] for x in out["comments"]] == ["comment:1", "line:1", "review:2", "review:3"]


@pytest.mark.parametrize("state,merged,want", [("closed", True, "merged"), ("closed", False, "closed")])
def test_read_pr_state(state, merged, want):
    assert read(gh_pr(pr={"state": state, "merged": merged, "head": {"sha": "s"}}))["state"] == want


def test_read_pr_pages():
    http = gh_pr(issue=[c(i, "own", "OWNER") for i in range(150)])
    assert len(read(http)["comments"]) == 150
    assert len([u for _, u, _ in http.calls if "/issues/7/comments" in u]) == 2


def test_failed_checks_and_statuses():
    checks = (200, {"check_runs": [{"name": "unit", "conclusion": "failure"}, {"name": "lint", "conclusion": "success"},
                                   {"name": "slow", "conclusion": None}, {"name": "e2e", "conclusion": "timed_out"}]})
    statuses = (200, {"statuses": [{"context": "ci/build", "state": "error"}, {"context": "ok", "state": "success"},
                                   {"context": "ci/x", "state": "failure"}]})
    http = gh_pr(checks=checks, statuses=statuses)
    assert read(http)["failed_checks"] == ["unit", "e2e", "ci/build", "ci/x"]
    assert any(f"{API}/commits/abc/check-runs" in u for _, u, _ in http.calls)
    assert read(gh_pr(checks=(403, {}), statuses=statuses))["failed_checks"] == ["ci/build", "ci/x"]


def test_read_pr_raises():
    with pytest.raises(PRError):
        read(Host({("GET", "/pulls/7"): (404, {})}))
    with pytest.raises(Rejected):
        read(Host({}), cred=BB)


def bb_pr(private, state="OPEN", participants=()):
    def comment(i, uuid, kind="user", **extra):
        return {"id": i, "content": {"raw": "hi"}, "created_on": iso(T0 + 5), "links": {"html": {"href": f"u{i}"}},
                "user": {"uuid": uuid, "nickname": uuid.strip("{}"), "type": kind}, **extra}
    second = f"{BBAPI}/pullrequests/5/comments?page=2"
    return Host({
        ("GET", "/comments?page=2"): (200, {"values": [comment(3, "{eve}"), comment(4, "{bot}", "app_user")]}),
        ("GET", "/pullrequests/5/comments"): (200, {"values": [comment(1, "{me}"), comment(2, "{x}", deleted=True)],
                                                    "next": second}),
        ("GET", "/pullrequests/5/statuses"): (200, {"values": [{"name": "build", "state": "FAILED"},
                                                               {"key": "ok", "state": "SUCCESSFUL"}]}),
        ("GET", "/pullrequests/5"): (200, {"state": state, "source": {"commit": {"hash": "abc123"}},
                                           "participants": list(participants)}),
        ("GET", "/commit/abc123"): (200, {"hash": "abc123full"}),
        ("GET", "/2.0/user"): (200, {"uuid": "{me}"}),
        ("GET", "/repositories/ws/r"): (200, {"is_private": private}),
    })


def test_read_pr_bitbucket_public_repo_only_starter():
    out = read(bb_pr(private=False), BB, BBURL, 5)
    assert [(x["author"], x["may_wake"], x["bot"]) for x in out["comments"]] == [
        ("me", True, False), ("eve", False, False), ("bot", False, True)]
    assert (out["state"], out["head"], out["failed_checks"]) == ("open", "abc123full", ["build"])


def test_read_pr_bitbucket_private_repo_and_changes_requested():
    asked = {"state": "changes_requested", "participated_on": iso(T0 + 7), "user": {"uuid": "{rev}", "nickname": "rev"}}
    out = read(bb_pr(private=True, state="DECLINED", participants=[asked, {"state": "approved"}]), BB, BBURL, 5)
    assert out["state"] == "closed"
    assert [x["may_wake"] for x in out["comments"]] == [True, True, False, True]
    assert out["comments"][-1]["author"] == "rev" and out["comments"][-1]["at"] == T0 + 7


def test_proven_draft_loses_its_missing_list():
    body = "Opened by superlite-cloud for ada.\n\nNot finished. Missing:\n- no final review\n- red\n\nMy note"
    clean = "Opened by superlite-cloud for ada.\n\nMy note"
    http = gh_host(found=[{**NEW, "draft": True, "node_id": "PR_abc", "body": body.replace("\n", "\r\n")}])
    http.routes[("PATCH", "/pulls/7")] = (200, {})
    go(http)
    assert http.bodies("PATCH") == [{"body": clean}]
    found = {**BBNEW, "draft": True, "title": "t", "description": body, "source": {"repository": {"full_name": "ws/r"}}}
    http = bb_host(found=[found])
    go(http, BB, "bitbucket", BBURL)
    assert http.bodies("PUT") == [{"title": "t", "draft": False, "description": clean}]


def test_read_pr_private_org_member_shown_as_contributor():
    http = gh_pr(issue=[c(1, "mem", "CONTRIBUTOR"), c(2, "passer", "CONTRIBUTOR")],
                 perms={"mem": (200, {"permission": "write"}), "passer": (200, {"permission": "read"})})
    assert [x["may_wake"] for x in read(http)["comments"]] == [True, False]


def test_read_pr_bitbucket_token_without_account_access_still_reads():
    http = bb_pr(private=False)
    http.routes[("GET", "/2.0/user")] = (403, {})
    out = read(http, BB, BBURL, 5)
    assert out["comments"] and not any(x["may_wake"] for x in out["comments"])
