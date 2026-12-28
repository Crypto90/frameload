"""Send to GitHub: a game's report becomes an issue in FrameLoad's repository (or one the player chose).

For testing many games: when one crashes, Send to GitHub in What Happened (or the Launch Log) sends
the report, and the issues can be worked through later. GitHub needs a token for this, and FrameLoad
ships none: the player creates their own (fine-grained, access to that one repository, permission
Issues: read and write) and pastes it in System > Crash Reports. It is kept in DATA_DIR/github_token
(0600), never in config.json (GET /api/config hands that out), never returned by the API, and only
ever sent to api.github.com.

The report is the one Copy Log gives (sessions.report_text: home folder, host name, addresses and
Steam ids removed). A report whose signature (game, version, outcome, crash place) already has an
open issue becomes a comment on it instead of a second issue, and a session is sent only once.

Anybody may be able to read the issue, and patterns cannot find everything that is personal. So the
player looks first: prepare() does everything but the sending and keeps the text it hands out, and
send() posts the text of that id as it was shown, or nothing.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import secrets
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from ..config import DATA_DIR

API = "https://api.github.com"
DEFAULT_REPO = "Crypto90/frameload"
TOKEN_FILE = os.path.join(DATA_DIR, "github_token")
STATE_FILE = os.path.join(DATA_DIR, "github_reports.json")
BODY_MAX = 65000             # GitHub refuses issue bodies and comments over 65,536 characters
NOTE_MAX = 1000
TITLE_MAX = 200
LABEL = "crash-report"
SEARCH_PAGES = 3             # open issues looked through for a signature (100 each)
TIMEOUT = 20
PREPARED_MAX = 5             # texts that were shown and may still be sent; the oldest goes first
PREPARED_SECONDS = 15 * 60
REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
TOKEN_RE = re.compile(r"^(?:github_pat_[A-Za-z0-9_]{20,255}|gh[pousr]_[A-Za-z0-9]{20,255})$")
SIGNATURE_RE = re.compile(r"frameload-signature: ([0-9a-f]{12})")
OUTCOME_LABELS = {"crashed": "crash", "gpu_hang": "gpu-hang", "out_of_memory": "out-of-memory",
                  "guard_memory": "freeze-guard", "guard_frozen": "freeze-guard", "start_failed": "start-failed",
                  "no_picture": "no-picture", "interrupted": "interrupted"}
NO_TOKEN = "Add a GitHub token in System > Crash Reports first."
NOT_SHOWN = "FrameLoad now shows a report before it sends it. Reload this page, then press Send to GitHub again."

_lock = threading.Lock()
_prepared: Dict[str, Dict[str, Any]] = {}  # id -> what prepare() handed out; only in memory


class _OnlyGitHub(urllib.request.HTTPRedirectHandler):
    """GitHub leads on from the old name of a repository, and the token goes along: only to its API."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        if not newurl.startswith(API + "/"):
            raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_urlopen = urllib.request.build_opener(_OnlyGitHub).open  # tests replace it


class GitHubError(Exception):
    pass


# --------------------------------------------------------------------------- settings
def _config() -> Dict[str, Any]:
    from ..config import Config
    return Config.get().raw.setdefault("reports", {})


def repo() -> str:
    value = str(_config().get("github_repo") or "").strip()
    return value if REPO_RE.match(value) else DEFAULT_REPO


def _token() -> str:
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            value = f.read().strip()
    except OSError:
        return ""
    return value if TOKEN_RE.match(value) else ""


def settings() -> Dict[str, Any]:
    """What the dashboard may know: the repository and whether a token is set (its last 4 characters)."""
    token = _token()
    return {"repo": repo(), "default_repo": DEFAULT_REPO, "configured": bool(token),
            "hint": f"...{token[-4:]}" if token else ""}


def save_settings(body: Dict[str, Any]) -> Dict[str, Any]:
    """Sets the repository and/or the token ("token": "" or "clear": true removes it)."""
    from ..config import Config
    if "repo" in body:
        value = str(body.get("repo") or "").strip().strip("/")
        if value.startswith("https://github.com/"):
            value = value[len("https://github.com/"):].strip("/")
        if value.endswith(".git"):
            value = value[:-4]
        if value and not REPO_RE.match(value):
            raise ValueError("The repository must look like owner/name, for example Crypto90/frameload.")
        _config()["github_repo"] = value or DEFAULT_REPO
        Config.get().save()
    if body.get("clear"):
        try:
            os.remove(TOKEN_FILE)
        except OSError:
            pass
    elif body.get("token"):
        token = str(body["token"]).strip()
        if not TOKEN_RE.match(token):
            raise ValueError("That is not a GitHub token (they start with github_pat_ or ghp_).")
        os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
        fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(token + "\n")
        try:
            os.chmod(TOKEN_FILE, 0o600)
        except OSError:
            pass
    return settings()


# --------------------------------------------------------------------------- GitHub's API
def _request(method: str, path: str, data: Optional[Dict[str, Any]] = None, token: str = "") -> Tuple[int, Any]:
    from .. import __version__
    token = token or _token()
    if not token:
        raise GitHubError(NO_TOKEN)
    req = urllib.request.Request(API + path, method=method,
                                 data=json.dumps(data).encode("utf-8") if data is not None else None)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("User-Agent", f"FrameLoad/{__version__}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        try:
            with _urlopen(req, timeout=TIMEOUT) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        return status, json.loads(raw) if raw else None
    except (OSError, http.client.HTTPException, ValueError) as e:  # also an answer that broke off
        if method == "POST":
            raise GitHubError(f"GitHub's answer did not arrive ({getattr(e, 'reason', e)}), so it may have the report all "
                              "the same. Send it again: FrameLoad looks for it first.") from None
        raise GitHubError(f"GitHub cannot be reached: {getattr(e, 'reason', e)}") from None


def _explain(status: int, payload: Any, what: str, to: str) -> GitHubError:
    """what: "see", "read", "comment" or "create", what was to be done with the issues of the repository."""
    message = str(payload.get("message") or "") if isinstance(payload, dict) else ""
    if status == 401:
        return GitHubError("GitHub refused the token (wrong, expired or revoked). Create a new one.")
    if status == 429 or "rate limit" in message.lower():
        return GitHubError("GitHub was asked too often and takes nothing for now. Try again later.")
    if status in (403, 404):
        cannot = {"see": f"The token cannot see issues in {to}.", "read": f"The token cannot read issues in {to}.",
                  "comment": f"The token cannot comment on issues in {to}.", "create": f"The token cannot create issues in {to}."}
        return GitHubError(" ".join([cannot[what], "Give it access to that repository with the permission Issues: read and write.",
                                     *([f"GitHub says: {message}"] if message else [])]))
    if status == 410:
        return GitHubError(f"Issues are turned off in {to}.")
    return GitHubError(f"GitHub answered {status}: {message}" if message else f"GitHub answered {status}.")


def check() -> Dict[str, Any]:
    """Test: whether the token can see the repository and whether it has issues. Creates nothing,
    so a token without Issues: write passes here and fails at the first report."""
    try:
        status, payload = _request("GET", f"/repos/{repo()}")
        if status != 200:
            raise _explain(status, payload, "see", repo())
        if not payload.get("has_issues", True):
            raise GitHubError(f"Issues are turned off in {repo()}.")
    except GitHubError as e:
        return {"success": False, "error": str(e), **settings()}
    return {"success": True, "message": f"FrameLoad can reach {payload.get('full_name') or repo()}.", **settings()}


# --------------------------------------------------------------------------- the report
def _state() -> Dict[str, Any]:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("signatures", {})
    data.setdefault("sent", {})
    return data


def _save_state(data: Dict[str, Any]) -> None:
    sent = data.get("sent") or {}
    if len(sent) > 500:  # the oldest go first
        data["sent"] = dict(sorted(sent.items(), key=lambda kv: kv[1].get("time", 0))[-500:])
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, STATE_FILE)


def _main_finding(record: Optional[Dict[str, Any]], findings: List[Dict[str, Any]]) -> str:
    for f in findings:
        if f.get("severity") in ("error", "warn"):
            return str(f.get("title", ""))
    return ""


def signature(pkg: str, dep: Dict[str, Any], record: Optional[Dict[str, Any]], findings: List[Dict[str, Any]]) -> str:
    """The same problem of the same game version gives the same signature. Only fixed strings go in
    (a cause can name seconds or memory sizes, finding titles do not)."""
    parts = [pkg, str(dep.get("version_code") or "")]
    if record:
        parts += [str(record.get("outcome", "")), str(record.get("signal", "")), str(record.get("library", ""))]
        if not record.get("library"):
            parts.append(_main_finding(record, findings))
    else:
        parts += ["live", _main_finding(None, findings)]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:12]


def _visible(text: str) -> str:
    """What a screen does not show, and what turns the text around it, written out (<U+202E>): the player looks at the
    text, so there must be nothing in it that cannot be seen."""
    return "".join(c if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Zl", "Zp") else f"<U+{ord(c):04X}>"
                   for c in text)


def _fence(text: str) -> str:
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    return "`" * max(4, longest + 1)


def _fit(report: str, room: int) -> str:
    if len(report) <= room:
        return report
    head = min(8000, room // 4)
    return report[:head] + "\n\n[... cut to fit GitHub's size limit; Save Log has everything ...]\n\n" + report[-(room - head - 100):]


def _compose(pkg: str, dep: Dict[str, Any], record: Optional[Dict[str, Any]], findings: List[Dict[str, Any]],
             report: str, note: str, sig: str, again_of: Optional[int] = None, comment: bool = False) -> Tuple[str, str]:
    from .. import __version__
    from .sessions import redact
    title_name = dep.get("title") or pkg
    version = str(dep.get("version_name") or "")
    if record:
        what = record.get("headline") or record.get("outcome") or "Session report"
    else:
        what = f"{title_name}: {_main_finding(None, findings) or 'launch log'}"
    title = " ".join(_visible(redact(f"{what} - {pkg} {version}", keep=version)).split())[:TITLE_MAX]

    lines = []
    if comment:
        lines += ["**Seen again.**", ""]
    lines += [f"**Game:** {title_name} (`{pkg}`) {version} (code {dep.get('version_code', '?')}), "
              f"{'VR' if dep.get('is_vr', True) else '2D'}"]
    if record:
        lines.append(f"**What happened:** {record.get('headline', '')}")
        if record.get("cause"):
            lines.append(f"**Cause:** {record['cause']}")
        if record.get("end"):
            lines.append(f"**Ended:** {time.strftime('%Y-%m-%d %H:%M', time.localtime(float(record['end'])))}"
                         f" after {int(record.get('duration') or 0)} s")
    else:
        lines.append("**What happened:** no finished session recorded; this is the current launch log.")
    lines.append(f"**FrameLoad:** {__version__}")
    if again_of:
        lines.append(f"**Earlier issue:** #{again_of} (closed)")
    note = redact(note.strip())[:NOTE_MAX]
    if note:
        lines += ["", "**Note from the player:**", "> " + note.replace("\n", "\n> ")]
    head = _visible(redact("\n".join(lines), keep=version)) + "\n\n"  # a cause can name a file, a title anything
    report = _visible(report)
    tail = f"\n\n<sub>Sent from FrameLoad. frameload-signature: {sig}</sub>\n"
    fence = _fence(report)
    room = BODY_MAX - len(head) - len(tail) - 2 * len(fence) - 80
    report = _fit(report, room)
    body = (head + f"<details><summary>Report ({max(1, round(len(report) / 1024))} KB)</summary>\n\n"
            f"{fence}text\n{report.rstrip()}\n{fence}\n\n</details>" + tail)
    return title, body[:BODY_MAX]


def _look_at(name: str) -> Tuple[str, Optional[bool]]:
    """What the repository is called now, because GitHub takes no report under an old name; and whether it is public,
    None when GitHub does not say."""
    status, payload = _request("GET", f"/repos/{name}")
    if status == 401:
        raise _explain(status, payload, "read", name)
    if status != 200 or not isinstance(payload, dict):
        return name, None
    if payload.get("has_issues") is False:
        raise GitHubError(f"Issues are turned off in {name}.")
    now, private = str(payload.get("full_name") or ""), payload.get("private")
    return (now if REPO_RE.match(now) else name), (not private if isinstance(private, bool) else None)


def _find_open_issue(sig: str, to: str) -> Optional[Dict[str, Any]]:
    """An open issue (not a pull request) whose body carries the signature."""
    marker = f"frameload-signature: {sig}"
    for page in range(1, SEARCH_PAGES + 1):
        status, payload = _request("GET", f"/repos/{to}/issues?state=open&per_page=100&page={page}")
        if status != 200:
            raise _explain(status, payload, "read", to)
        if not isinstance(payload, list):
            return None
        for issue in payload:
            if not issue.get("pull_request") and marker in (issue.get("body") or ""):
                return issue
        if len(payload) < 100:
            return None
    return None


def _where_to(sig: str, to: str) -> Tuple[Optional[Dict[str, Any]], Optional[int]]:
    """The open issue about the same problem, which gets a comment, or None for a new issue; and the number of the
    closed one that a new issue names."""
    again_of = None
    known = _state()["signatures"].get(f"{to}#{sig}")
    if known:
        status, payload = _request("GET", f"/repos/{to}/issues/{known['number']}")
        # One that was moved to another repository is answered from there: its number means another issue here.
        here = status == 200 and str(payload.get("html_url")).lower() == f"https://github.com/{to}/issues/{known['number']}".lower()
        if here and payload.get("state") == "open":
            return payload, None
        if here:
            again_of = known["number"]
    issue = _find_open_issue(sig, to)  # also after a closed one: somebody may have opened the next one meanwhile
    return issue, None if issue else again_of


def _log_time(dep: Dict[str, Any]) -> int:
    try:
        return int(os.path.getmtime(os.path.join(dep.get("base") or dep.get("anchor") or "", "launch.log")))
    except OSError:
        return 0


def _already(done: Dict[str, Any]) -> Dict[str, Any]:
    at = re.match(r"https://github\.com/([^/]+/[^/]+)/", str(done.get("url") or ""))  # the repository may be another one now
    return {"success": True, "already": True, "number": done.get("number"), "url": done.get("url"),
            "comment": bool(done.get("comment")), "repo": at.group(1) if at else repo()}


def _forget_old() -> None:
    for key in [k for k, shown in _prepared.items() if time.monotonic() - shown["time"] > PREPARED_SECONDS]:
        del _prepared[key]


def _note_sent(shown: Dict[str, Any], number: int, url: Any, issue_url: Any) -> Dict[str, Any]:
    state, now = _state(), int(time.time())
    done = {"number": number, "url": url, "comment": shown["number"] is not None, "time": now}
    state["signatures"][f"{shown['repo']}#{shown['signature']}"] = {"number": number, "url": issue_url, "time": now}
    shown["sent"] = state["sent"][shown["key"]] = done
    try:
        _save_state(state)
    except OSError:
        pass
    return done


def _arrived(key: str, issue: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """GitHub took this session's text at an earlier try and only its answer was lost: noted now, not sent twice."""
    for shown in list(_prepared.values()):
        if not issue or shown["key"] != key or not shown.get("tried"):
            continue
        texts: Any = [issue]
        if shown["number"]:  # the last page of its comments
            page = max(1, -(-int(issue.get("comments") or 0) // 100))
            _, texts = _request("GET", f"/repos/{shown['repo']}/issues/{issue['number']}/comments?per_page=100&page={page}")
        for text in texts if isinstance(texts, list) else []:
            if str(text.get("body")).split() == shown["post"]["body"].split():
                return _note_sent(shown, issue["number"], text.get("html_url"), issue.get("html_url"))
    return None


def prepare(pkg: str, source: str = "session", note: str = "") -> Dict[str, Any]:
    """Everything up to the sending: where the game's report would go, whether anybody can read it there, and the text
    as send(id) will post it. Sends nothing. A session that was sent before answers with the issue it went to."""
    from . import launchlog, sessions
    from .installed import InstalledManager

    if not _token():
        return {"success": False, "error": NO_TOKEN}
    dep = InstalledManager.get_game(pkg)
    if not dep:
        return {"success": False, "error": f"Game {pkg} is not installed."}
    record = sessions.load(pkg)
    if source == "live" and record and record.get("start") != sessions.current_start(dep):
        record = None  # the live log is a newer session than the record
    if source != "live" and not record:
        source = "live"

    sent = _state()["sent"]
    key = f"{pkg}:{record.get('end')}" if record else ""
    if key in sent:
        return _already(sent[key])
    report = sessions.report_text(pkg, source=source)
    findings = (record or {}).get("findings") or launchlog.diagnose(report.splitlines())
    sig = signature(pkg, dep, record, findings)
    if not record:  # a log that still grows is sent once per start, and again when it shows another problem
        key = f"{pkg}:live:{sessions.current_start(dep) or _log_time(dep)}:{sig}"
        if key in sent:
            return _already(sent[key])
    setting = to = repo()
    try:
        to, public = _look_at(setting)
        issue, again_of = _where_to(sig, to)
        with _lock:
            done = _arrived(key, issue)
        if done:
            return _already(done)
    except GitHubError as e:
        return {"success": False, "error": str(e), "repo": to}
    title, body = _compose(pkg, dep, record, findings, report, note, sig, again_of=again_of, comment=issue is not None)
    labels = [LABEL] + ([OUTCOME_LABELS[record["outcome"]]] if record and record.get("outcome") in OUTCOME_LABELS else [])
    # What is posted, and shown. A comment has neither a title nor labels.
    post = {"body": body} if issue else {"title": title, "body": body, "labels": labels}
    shown = {"setting": setting, "repo": to, "number": issue["number"] if issue else None, "post": post, "key": key, "signature": sig,
             "package": pkg, "time": time.monotonic()}
    report_id = secrets.token_urlsafe(16)
    with _lock:
        _forget_old()
        while len(_prepared) >= PREPARED_MAX:
            del _prepared[next(iter(_prepared))]
        _prepared[report_id] = shown
    return {"success": True, "id": report_id, "repo": to, "public": public, "comment": issue is not None,
            "number": shown["number"], "again_of": again_of, "signature": sig, **post}


def _look_again(why: str) -> Dict[str, Any]:
    return {"success": False, "look_again": True, "error": " ".join([why, "Nothing was sent."]), "repo": repo()}


def send(report_id: str) -> Dict[str, Any]:
    """Posts what prepare() handed out under this id, exactly that: a new issue, or a comment on the open issue with the
    same signature. When the text is gone or would go somewhere else by now, nothing is sent ("look_again").
    The same session is sent once; sending it again answers with the issue it went to."""
    if not _token():
        return {"success": False, "error": NO_TOKEN}
    with _lock:
        _forget_old()
        shown = _prepared.get(report_id)
        if not shown:
            return _look_again("FrameLoad keeps a text it showed for 15 minutes, and not over a restart.")
        to, sig, number, post = shown["repo"], shown["signature"], shown["number"], shown["post"]
        done = shown.get("sent") or _state()["sent"].get(shown["key"])
        if done:
            return _already(done)
        if shown["setting"] != repo():
            return _look_again(f"Reports go to {repo()} now.")
        try:
            issue, _ = _where_to(sig, to)
            done = _arrived(shown["key"], issue)
            if done:
                return _already(done)
            if number and (not issue or issue["number"] != number):
                return _look_again(f"Issue #{number} is not open any more.")
            if issue and not number:
                return _look_again(f"Issue #{issue['number']} about the same problem is open by now.")
            shown["tried"] = True
            if issue:
                status, payload = _request("POST", f"/repos/{to}/issues/{number}/comments", post)
                if status != 201:
                    raise _explain(status, payload, "comment", to)
                url, issue_url = payload.get("html_url") or issue.get("html_url"), issue.get("html_url")
            else:
                status, payload = _request("POST", f"/repos/{to}/issues", post)
                if status == 422:  # a label GitHub would not take: the report matters more
                    status, payload = _request("POST", f"/repos/{to}/issues", {"title": post["title"], "body": post["body"]})
                if status != 201:
                    raise _explain(status, payload, "create", to)
                number = payload["number"]
                url = issue_url = payload.get("html_url")
        except GitHubError as e:
            return {"success": False, "error": str(e), "repo": to}
        comment = _note_sent(shown, number, url, issue_url)["comment"]
    print(f"[FrameLoad] Report of {shown['package']} sent to {to} #{number}{' (comment)' if comment else ''}")
    return {"success": True, "number": number, "url": url, "comment": comment, "repo": to, "signature": sig}
