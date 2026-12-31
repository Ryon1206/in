#!/usr/bin/env python3
"""Instagram万能APIツール（ライブラリ+CLI）。

非公式ライブラリinstagrapi経由でモバイルアプリの非公開APIを使う。
公式APIに無い機能（ノートいいね等）を含む。利用は自己責任で、
アカウント制限リスクがある。制限/challenge検出時は即停止し、
制限回避・検知回避・プロキシ切り替えは行わない。

ライブラリ:
    from instagram_api import InstagramAPI
    api = InstagramAPI.from_env()
    notes = api.notes_list()

CLI:
    python instagram_api.py notes-list
    python instagram_api.py dm-send "こんにちは" --user-id 12345
変更操作は実行前に内容を表示して確認する（--yesで省略、--dry-runで送信なし）。

認証: IG_USERNAME / IG_PASSWORD / IG_PASSWORD_FILE（ソースに書かない）
終了コード: 0成功 1一般 2引数 3認証 4通信 5API 6制限 7状態ファイル
"""
from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Protocol, Sequence

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_SESSION_PATH = BASE_DIR / "session.json"
DEFAULT_STATE_PATH = BASE_DIR / "state.json"
HEART_EMOJI = "\u2764\ufe0f"  # ❤️
NOTE_ID_RE = re.compile(r"^[0-9]{5,25}$")  # ASCII数字のみ（Unicode数字は不可）
DEFAULT_DELAY_SECONDS = 3.0

# Instants（内部名QuickSnap）: 実在確認済みエンドポイントのみ使う。
# 受信一覧はGraphQL IGQuickSnapGetQuickSnapsQuery（root field
# xdt_get_quick_snaps）。MoonshotアプリIDでないと空が返ることが
# 実測報告されている（GramGrab Issue #100、2026-07-27実機確認）。
# client_doc_idはバージョン依存で変わり得る。
INSTANTS_FEED_FRIENDLY_NAME = "IGQuickSnapGetQuickSnapsQuery"
# 旧値は桁落ち（...480931578...）で無効だった。最新は
# instagram-persisted-query-diff diff 1586（457.0.0.55.73、2026-12-21時点の
# 最新diff 1603=461.0.0.0.22まで変更なし）。解決失敗時のみ旧候補へ落とす。
INSTANTS_FEED_CLIENT_DOC_ID = "137791389012854211040788083539"
INSTANTS_FEED_CLIENT_DOC_ID_CANDIDATES = (
    INSTANTS_FEED_CLIENT_DOC_ID,
    "13779138907624582369801481657",  # GramGrab現行config（450.0.0.35.77）
    "13779138904809319315782061537",  # GramGrab Issue #100実測（2026-07-27）
)
INSTANTS_APP_ID = "124024574287414"  # Instants/Moonshot
# 宛先: besties=親しい友達（Issue #2705実測）、
# mutual_followers=相互フォロー（instagrapi実測・live test）
INSTANTS_AUDIENCES = {
    "close_friends": "besties",
    "mutuals": "mutual_followers",
    "besties": "besties",
    "mutual_followers": "mutual_followers",
}

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_NETWORK = 4
EXIT_API = 5
EXIT_RATE_LIMIT = 6
EXIT_STATE = 7


# ---------------------------------------------------------------------------
# 例外
# ---------------------------------------------------------------------------

class ToolError(Exception):
    """ユーザーに表示して安全に終了するための基底例外。"""

    exit_code = EXIT_ERROR


class UsageError(ToolError):
    exit_code = EXIT_USAGE


class AuthError(ToolError):
    """ログイン失敗・セッション期限切れ・チャレンジ要求など。"""

    exit_code = EXIT_AUTH


class SessionExpiredError(AuthError):
    """保存セッションの期限切れが明確な場合のみ。再ログイン1回を許可する。"""


class NetworkError(ToolError):
    """接続断・タイムアウトなどの通信障害。"""

    exit_code = EXIT_NETWORK


class ApiError(ToolError):
    """API が失敗を返した、またはレスポンス形式が想定と違う。"""

    exit_code = EXIT_API


class RateLimitError(ToolError):
    """アクセス制限。検出したら処理を即座に停止する。"""

    exit_code = EXIT_RATE_LIMIT


class NoteNotFoundError(ApiError):
    """対象ノートが削除済み、または存在しない。"""


class StateError(ToolError):
    """state.json / session.json の読み書き失敗。"""

    exit_code = EXIT_STATE


# ---------------------------------------------------------------------------
# クライアント抽象（テストではモックに差し替える）
# ---------------------------------------------------------------------------

class NoteLike(Protocol):
    """instagrapi の Note オブジェクトのうち本ツールが使う属性。"""

    id: Any
    text: str
    user: Any  # .pk / .username を持つ、または None


class InstagramClient(Protocol):
    """本ツールが使うクライアント操作。instagrapi.Client が満たす。"""

    user_id: Any
    uuid: str

    def get_notes(self) -> list: ...

    def private_request(self, endpoint: str, data: dict) -> dict: ...


# ---------------------------------------------------------------------------
# 状態管理
# ---------------------------------------------------------------------------

class StateStore:
    """処理済み（いいね済み）ノート ID を state.json で管理する。

    - 保存は一時ファイル + os.replace によるアトミック書き込み。
    - 1 件成功するごとに保存するので、途中終了しても成功分は失われない。
    - 破損していた場合は .bak にバックアップして明示的にエラーにする
      （勝手に空へ初期化して再いいねする事故を防ぐため）。
    """

    def __init__(self, path: Path = DEFAULT_STATE_PATH) -> None:
        self.path = Path(path)
        self._liked: set[str] = set()
        self._loaded = False

    def load(self) -> set[str]:
        """状態を読み込む。ファイルがなければ空集合。

        不正UTF-8・JSON構文エラー・構造不正はすべて破損として扱い、
        バックアップを作成してから StateError にする。
        """
        if self.path.is_symlink() and not self.path.exists():
            raise StateError(
                f"状態ファイルが壊れたシンボリックリンクです: {self.path}。"
                "リンク先を確認するか、リンクを削除して再実行してください。")
        if not self.path.exists():
            self._liked = set()
            self._loaded = True
            return set(self._liked)
        try:
            raw_bytes = self.path.read_bytes()
        except OSError as exc:
            raise StateError(f"状態ファイルを読めません: {self.path} ({exc})") from exc
        try:
            raw = raw_bytes.decode("utf-8-sig")  # BOM許容。UnicodeDecodeErrorも破損扱い
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("トップレベルがオブジェクトではありません")
            if "liked" not in data:
                raise ValueError("'liked' が存在しません")
            liked = data["liked"]
            if not isinstance(liked, list):
                raise ValueError("'liked' がリストではありません")
            ids = set()
            for item in liked:
                if not isinstance(item, str):
                    raise ValueError(f"'liked' に文字列以外が含まれています: {item!r}")
                # validate_note_id の UsageError も破損として扱う（下で捕捉）
                ids.add(validate_note_id(item))
        except (ValueError, KeyError, TypeError, UsageError) as exc:
            # UnicodeDecodeError / JSONDecodeError は ValueError の派生。
            # 不正なデータを空状態として自動初期化しない。
            # バックアップに失敗しても元ファイルは削除・上書きしない。
            try:
                backup = self._backup_corrupt_file(raw_bytes)
            except StateError as backup_exc:
                raise StateError(
                    f"状態ファイルが破損しています: {self.path} ({exc})。"
                    f"バックアップにも失敗しました: {backup_exc}。"
                    "元ファイルは変更していません。内容を確認してください。"
                ) from exc
            raise StateError(
                f"状態ファイルが破損しています: {self.path} ({exc})。"
                f"バックアップを作成しました: {backup}。"
                "内容を確認して修正するか、ファイルを削除して再実行してください。"
            ) from exc
        self._liked = ids
        self._loaded = True
        return set(self._liked)

    def _backup_corrupt_file(self, raw_bytes: bytes) -> Path:
        stamp = time.strftime("%Y%m%d%H%M%S")
        backup = self.path.with_name(f"{self.path.name}.bak-{stamp}")
        suffix = 1
        while backup.exists():
            backup = self.path.with_name(f"{self.path.name}.bak-{stamp}-{suffix}")
            suffix += 1
        try:
            # O_EXCL で新規作成のみ。作成時点で権限600にし、
            # 既存バックアップや元ファイルを上書きしない。
            fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(raw_bytes)
            except BaseException:
                with contextlib.suppress(OSError):
                    backup.unlink()
                raise
        except OSError as exc:
            raise StateError(f"破損ファイルのバックアップに失敗しました: {exc}") from exc
        return backup

    @contextlib.contextmanager
    def _locked(self):
        """並行実行で記録が上書き消失しないようファイルロックを取る。

        ロックファイルは状態ファイルの隣に 600 で作る。
        fcntl がない環境ではロックなしで続行する。
        """
        try:
            import fcntl
        except ImportError:
            yield
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lock_path = self.path.with_name(f".{self.path.name}.lock")
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as exc:
            raise StateError(
                f"状態ファイルのロックに失敗しました: {self.path} ({exc})") from exc
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    @property
    def liked(self) -> set[str]:
        if not self._loaded:
            self.load()
        return set(self._liked)

    def __contains__(self, note_id: str) -> bool:
        return note_id in self.liked

    def mark_liked(self, note_id: str) -> None:
        """いいね成功を記録して即座に保存する。"""
        note_id = validate_note_id(note_id)
        with self._locked():
            self.load()  # ロック内で最新状態を読み直し、他プロセス分と統合
            self._liked.add(note_id)
            self._save()

    def mark_unliked(self, note_id: str) -> None:
        """いいね解除成功を記録して即座に保存する。"""
        note_id = validate_note_id(note_id)
        with self._locked():
            self.load()
            self._liked.discard(note_id)
            self._save()

    def _save(self) -> None:
        payload = json.dumps(
            {"liked": sorted(self._liked)}, ensure_ascii=False, indent=2
        ) + "\n"
        tmp: Optional[Path] = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # mkstemp は一意な名前を権限600で新規作成する（既存を開かない）
            fd, tmp_name = tempfile.mkstemp(
                dir=self.path.parent, prefix=f".{self.path.name}.tmp-")
            tmp = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
            tmp = None
        except OSError as exc:
            if tmp is not None:
                with contextlib.suppress(OSError):
                    tmp.unlink(missing_ok=True)
            raise StateError(f"状態ファイルを保存できません: {self.path} ({exc})") from exc


# ---------------------------------------------------------------------------
# 入力検証・エラー分類
# ---------------------------------------------------------------------------

def validate_note_id(note_id: str) -> str:
    """ノート ID（数字のみ）を検証して正規化する。不正なら UsageError。"""
    cleaned = str(note_id).strip()
    if not NOTE_ID_RE.match(cleaned):
        raise UsageError(f"不正なノートIDです: {note_id!r}（数字のみ指定してください）")
    return cleaned


_URL_RE = re.compile(r"https?://\S+")
# notes/create_emoji_reaction/ のようなエンドポイントパス。
# 例外文中のURL・パスに含まれる "notes" と "404 Not Found" が
# 組み合わさってノート不存在と誤判定しないよう、判定前に除去する。
_ENDPOINT_PATH_RE = re.compile(r"[a-z0-9_\-]+(?:/[a-z0-9_\-]+)+/?")

_RATE_LIMIT_KEYS = (
    "rate limit", "rate_limit", "ratelimit", "please wait", "please_wait",
    "wait a few minutes", "wait_a_few_minutes", "feedback_required",
    "feedback required", "action blocked", "action_blocked",
    "temporarily blocked", "too many requests", "too_many_requests",
    "pleasewaitfewminutes", "clientthrottled", "throttled", "actionblocked",
)
_CHALLENGE_KEYS = (
    "challenge", "checkpoint", "two_factor", "twofactor", "two factor",
    "bad_password", "badpassword", "bad password", "invalid password",
    "incorrect password", "password is incorrect", "bad_credentials",
    "badcredentials", "invalidpassword", "incorrectpassword",
    "two_factor_required", "twofactorrequired", "checkpoint_url",
    "checkpointurl", "challenge_required", "challengerequired",
)
# ノート不存在が明確と言える表現のみ（URL・パス除去後の本文で判定）
_NOTE_NOT_FOUND_KEYS = (
    "note not found", "note does not exist", "note doesn't exist",
    "note has been deleted", "note was deleted", "note is deleted",
    "note no longer exists", "note no longer available",
    "this note is no longer", "note_not_found", "note_deleted",
)
_NETWORK_KEYS = (
    "timeout", "timed out", "connection", "connecterror", "network",
    "dns", "name resolution", "unreachable", "eof occurred",
    "connectionerror", "readtimeout", "connecttimeout",
)


def _strip_urls_and_paths(text: str) -> str:
    """判定用にURLとエンドポイントパスを取り除く。"""
    text = _URL_RE.sub(" ", text)
    return _ENDPOINT_PATH_RE.sub(" ", text)


def _classify_text(name: str, message: str,
                   status: Optional[int] = None) -> ToolError:
    """例外名・メッセージ・ステータスから分類する（共通ロジック）。"""
    raw_lowered = f"{name} {message}".lower()
    lowered = _strip_urls_and_paths(f"{name} {message}").lower()
    display = message or name

    # challenge/checkpoint/2FAはURL・パス除去前に判定する。
    # 除去後だと "checkpoint/challenge" や challenge URL が消え、
    # セッション期限切れと誤判定して追加ログインが走り得る。
    if any(key in raw_lowered for key in _CHALLENGE_KEYS):
        return AuthError(
            f"認証エラーです。本人確認・パスワード等を確認してください"
            f"（追加ログインは試みません）: {display}"
        )
    if status == 429 or any(key in lowered for key in _RATE_LIMIT_KEYS) \
            or re.search(r"\bspam\b", lowered):
        return RateLimitError(f"アクセス制限を検出しました。処理を停止します: {display}")
    # Forbidden / Unauthorized 等は期限切れと断定しない。
    # LoginRequired("Forbidden") のような例外もここで認証エラーにする。
    if any(key in lowered for key in ("forbidden", "unauthorized")):
        return AuthError(
            f"認証エラーです。ログイン状態・本人確認を確認してください"
            f"（追加ログインは試みません）: {display}"
        )
    # セッション期限切れが明確な場合のみ SessionExpiredError（再ログイン1回可）。
    # instagrapi の LoginRequired は 403 + message="login_required" で発生する。
    # 空メッセージのLoginRequiredは期限切れと断定しない（安全側に停止）
    if name in ("LoginRequired", "ClientLoginRequired") and (
            "login_required" in lowered or "login required" in lowered):
        return SessionExpiredError(f"セッションの期限が切れています: {display}")
    if name in ("SessionExpired", "SessionExpiredError") or any(
        key in lowered
        for key in ("session_expired", "session expired", "session has expired")
    ):
        return SessionExpiredError(f"セッションの期限が切れています: {display}")
    if status in (401, 403) or any(
        key in lowered
        for key in ("login_required", "login required", "login failed")
    ):
        return AuthError(
            f"認証エラーです。ログイン状態・パスワード・本人確認を確認してください: {display}"
        )
    if any(key in lowered for key in _NETWORK_KEYS):
        return NetworkError(f"通信エラーです。接続を確認して再実行してください: {display}")
    # ノート不存在が明確な表現の場合のみ NoteNotFoundError。
    # 素の404（エンドポイント消失＝API仕様変更の可能性）は一般APIエラー。
    if any(key in lowered for key in _NOTE_NOT_FOUND_KEYS):
        return NoteNotFoundError(f"ノートが見つかりません（削除済みの可能性）: {display}")
    if status == 404 or "not found" in lowered or "does not exist" in lowered:
        return ApiError(
            f"APIエラーです（404。API仕様変更の可能性もあるため停止します）: {display}"
        )
    return ApiError(f"APIエラーです: {display}")


def classify_exception(exc: BaseException) -> ToolError:
    """instagrapi / requests 由来の例外を分類する。再試行はしない。"""
    if isinstance(exc, ToolError):
        return exc
    status = getattr(exc, "status_code", None) or getattr(
        getattr(exc, "response", None), "status_code", None
    )
    return _classify_text(type(exc).__name__, str(exc), status)


def ensure_api_ok(response: Any, action: str) -> dict:
    """API レスポンスの成功を検証する。未知の形式でも例外で落とさず分類する。

    message だけでなく error / error_type / error_title /
    feedback_message 等のフィールドも見て分類する。
    "rate" / "wait" のような短い部分一致では制限と判定しない。
    """
    if not isinstance(response, dict):
        raise ApiError(f"{action}: 想定外のレスポンス形式です: {type(response).__name__}")
    status = response.get("status")
    # status=okでもchallenge等のフィールドがあれば失敗として扱う
    challenge_parts = [f"{k}={response[k]}" for k in
                       ("challenge", "checkpoint_url", "two_factor_required",
                        "feedback_required") if response.get(k)]
    if status == "ok" and not challenge_parts and not response.get("errors"):
        return response
    parts = list(challenge_parts)
    for key in ("message", "error", "errors", "error_type", "error_title",
                "feedback_message", "status"):
        value = response.get(key)
        if value:
            parts.append(str(value))
    message = " / ".join(parts) or "不明なエラー"
    classified = _classify_text("", message)
    # 分類結果を保ったまま、どの操作で失敗したかを付ける
    raise type(classified)(f"{action}: {classified}") from None


def _validate_result(result: Any, action: str) -> Any:
    """変更操作の戻り値を厳密に検証する。

    False/None/空/エラー付きdict/失敗statusを成功扱いしない。
    True・status=okのdict・オブジェクト（モデル等）は成功とする。
    """
    if result is True:
        return result
    if isinstance(result, dict):
        if not result:
            raise ApiError(f"{action}: 空のレスポンスが返りました（失敗として扱います）。")
        if result.get("errors") or result.get("error"):
            classified = _classify_text("", str(result.get("errors") or result.get("error")))
            raise type(classified)(f"{action}: {classified}") from None
        status = result.get("status")
        if status not in (None, "ok"):
            classified = _classify_text("", " / ".join(
                str(result[k]) for k in ("message", "error_type", "status")
                if result.get(k)))
            raise type(classified)(f"{action}: {classified}") from None
        return result
    if result is None or result is False or result == "" or result == []:
        raise ApiError(f"{action}: 失敗を示す戻り値が返りました: {result!r}")
    if isinstance(result, (str, int, float)):
        raise ApiError(f"{action}: 想定外の戻り値が返りました: {result!r}")
    return result


# ---------------------------------------------------------------------------
# 認証情報・ログイン
# ---------------------------------------------------------------------------

def read_password(env: Optional[dict] = None) -> str:
    """環境変数 IG_PASSWORD、なければ IG_PASSWORD_FILE のファイルから読む。

    パスワードの前後空白は変質させない（ファイル末尾の改行のみ除去）。
    パスワード自体はログに出さない。
    """
    env = os.environ if env is None else env
    password = env.get("IG_PASSWORD", "")
    if password:
        return password
    file_value = env.get("IG_PASSWORD_FILE", "").strip()
    if file_value:
        path = Path(file_value).expanduser()
        if not path.is_file():
            raise AuthError(f"パスワードファイルが存在しません: {path}")
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise AuthError(f"パスワードファイルを読めません: {path} ({exc})") from exc
        try:
            password = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise AuthError(
                f"パスワードファイルがUTF-8ではありません: {path}") from exc
        # 末尾の改行（CRLF/LF）1つだけ除去し、前後の空白は保持する
        if password.endswith("\r\n"):
            password = password[:-2]
        elif password.endswith("\n") or password.endswith("\r"):
            password = password[:-1]
        if not password:
            raise AuthError(f"パスワードファイルが空です: {path}")
        return password
    raise AuthError(
        "パスワードが設定されていません。"
        "環境変数 IG_PASSWORD または IG_PASSWORD_FILE を設定してください。"
    )


def _redact(text: str, secret: str) -> str:
    """例外メッセージ等からパスワードを取り除く。"""
    return text.replace(secret, "***") if secret else text


def _classified_redacted(exc: BaseException, secret: str) -> ToolError:
    classified = classify_exception(exc)
    if secret and secret in str(classified):
        classified.args = (_redact(str(classified), secret),)
    return classified


def login(session_path: Path = DEFAULT_SESSION_PATH,
          env: Optional[dict] = None,
          client_factory: Optional[Callable[[], Any]] = None) -> InstagramClient:
    """instagrapi でログインする。セッションがあれば再利用する。

    安全方針:
    - 保存セッションの検証では client.login() を呼ばない。
      instagrapi の login() は既存セッション検証に失敗すると内部で
      再ログインするため、明示的な再ログインと合わせて最大2回になる。
      ここでは load_settings + get_timeline_feed() で検証し、
      期限切れが明確な場合のみ通常ログインを合計1回だけ行う。
    - 通信エラー・アクセス制限・challenge/checkpoint/2FA・
      パスワード不一致・原因不明のエラーでは即時終了し、
      追加ログインを一切試みない。
    - セッションファイル自体の破損は StateError（終了コード7）。
    - パスワードはログ・例外メッセージに含めない。
    client_factory はテストでモックを注入するための差し替え口。
    """
    env = os.environ if env is None else env
    session_path = Path(session_path)
    username = env.get("IG_USERNAME", "").strip()
    if not username:
        raise AuthError("環境変数 IG_USERNAME が設定されていません。")
    password = read_password(env)

    if client_factory is None:
        try:
            from instagrapi import Client
        except ImportError as exc:
            raise ToolError(
                "instagrapi がインストールされていません。"
                "`pip install -r requirements.txt` を実行してください。"
            ) from exc
        client_factory = Client

    def fresh_client() -> Any:
        client = client_factory()
        try:
            client.delay_range = [2, 5]
        except Exception:
            pass
        return client

    def save_session(client: Any) -> None:
        """セッションを権限600・アトミックに保存する。

        一時ファイルを 600 で新規作成してから dump_settings に書かせ、
        os.replace で置き換える（書き込み後にchmodしない）。
        """
        tmp: Optional[Path] = None
        try:
            session_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                dir=session_path.parent, prefix=f".{session_path.name}.tmp-")
            os.close(fd)
            tmp = Path(tmp_name)
            if client.dump_settings(tmp) is False:
                raise StateError("dump_settings が False を返しました。")
            tmp.chmod(0o600)  # 失敗を握りつぶさない（外側でStateError化）
            os.replace(tmp, session_path)
            tmp = None
        except Exception as exc:
            if tmp is not None:
                with contextlib.suppress(OSError):
                    tmp.unlink(missing_ok=True)
            raise StateError(
                _redact(f"セッションを保存できません: {session_path} ({exc})", password)
            ) from exc

    def do_login(client: Any) -> Any:
        try:
            result = client.login(username, password)
        except Exception as exc:
            raise _classified_redacted(exc, password) from exc
        try:
            _validate_result(result, "ログイン")
        except ApiError as exc:
            raise AuthError(f"ログインに失敗しました: {exc}") from exc
        save_session(client)
        return client

    if session_path.exists():
        client = fresh_client()
        try:
            client.load_settings(session_path)
        except Exception as exc:
            # セッションファイル自体の破損・読込失敗は状態ファイルエラー。
            # 追加ログインは試みず、削除して再実行してもらう。
            raise StateError(
                _redact(
                    f"セッションファイルを読めません（破損の可能性）: "
                    f"{session_path} ({exc})。ファイルを削除して再実行してください。",
                    password)
            ) from exc
        if not getattr(client, "user_id", None):
            raise StateError(
                f"セッションファイルにユーザー情報がありません: {session_path}。"
                "ファイルを削除して再実行してください。")
        # セッションのユーザー名とIG_USERNAMEが違えば旧アカウントで
        # 操作してしまうため、追加ログインもせず停止する
        session_username = getattr(client, "username", None)
        if session_username and str(session_username).lower() != username.lower():
            raise AuthError(
                f"保存セッションのユーザー名（{session_username}）が "
                f"IG_USERNAME（{username}）と一致しません。"
                "セッションファイルを削除して再実行してください。")
        with contextlib.suppress(Exception):
            client.username = username
        try:
            _validate_result(client.get_timeline_feed(),
                             "セッション確認")  # login()を呼ばず有効性を確認
        except Exception as exc:
            classified = _classified_redacted(exc, password)
            if not isinstance(classified, SessionExpiredError):
                # 通信・制限・challenge・不明等では追加ログインしない
                raise classified from exc
            print("保存セッションの期限切れを確認したため、"
                  "再ログインを1回だけ試みます。", file=sys.stderr)
        else:
            save_session(client)
            return client

    return do_login(fresh_client())


# ---------------------------------------------------------------------------
# ノート操作
# ---------------------------------------------------------------------------

def _private_request(client: InstagramClient, endpoint: str, data: dict,
                     action: str) -> dict:
    try:
        response = client.private_request(endpoint, data=data)
    except Exception as exc:
        raise classify_exception(exc) from exc
    return ensure_api_ok(response, action)


def like_note(client: InstagramClient, note_id: str) -> dict:
    """ノートにハートを付ける。成功判定済みレスポンスを返す。"""
    note_id = validate_note_id(note_id)
    return _private_request(
        client,
        "notes/create_emoji_reaction/",
        {"_uuid": client.uuid, "note_id": note_id, "emoji": HEART_EMOJI},
        f"ノート {note_id} へのいいね",
    )


def unlike_note(client: InstagramClient, note_id: str) -> dict:
    """ノートのハートを取り消す。成功判定済みレスポンスを返す。"""
    note_id = validate_note_id(note_id)
    return _private_request(
        client,
        "notes/delete_emoji_reaction/",
        {"_uuid": client.uuid, "note_id": note_id},
        f"ノート {note_id} のいいね解除",
    )


def fetch_notes(client: InstagramClient) -> list:
    try:
        notes = client.get_notes()
    except Exception as exc:
        raise classify_exception(exc) from exc
    if not isinstance(notes, list):
        raise ApiError("ノート一覧の取得結果が想定外の形式です。")
    return notes


def note_username(note: Any) -> str:
    user = getattr(note, "user", None)
    return getattr(user, "username", None) or "?"


def is_own_note(note: Any, my_user_id: Any) -> bool:
    user = getattr(note, "user", None)
    pk = getattr(user, "pk", None)
    return pk is not None and str(pk) == str(my_user_id)


# ---------------------------------------------------------------------------
# 一括処理
# ---------------------------------------------------------------------------

@dataclass
class BulkResult:
    total_notes: int = 0
    targets: int = 0
    skipped_done: int = 0
    skipped_own: int = 0
    succeeded: int = 0
    failed: int = 0
    failures: list[str] = field(default_factory=list)


def select_targets(notes: Sequence[Any], done: set[str],
                   my_user_id: Any) -> tuple[list[Any], int, int]:
    """対象ノートを選ぶ。自分のノート・処理済み・重複 ID を除外する。"""
    targets: list[Any] = []
    seen: set[str] = set()
    skipped_done = 0
    skipped_own = 0
    for note in notes:
        try:
            note_id = validate_note_id(str(getattr(note, "id", "")))
        except UsageError:
            continue  # ID が不正な項目は対象外
        if note_id in seen:
            continue
        seen.add(note_id)
        if is_own_note(note, my_user_id):
            skipped_own += 1
            continue
        if note_id in done:
            skipped_done += 1
            continue
        targets.append(note)
    return targets, skipped_done, skipped_own


def like_all(client: InstagramClient, state: StateStore, *,
             dry_run: bool = False,
             delay: float = DEFAULT_DELAY_SECONDS,
             confirm: Optional[Callable[[int], bool]] = None,
             sleep: Callable[[float], None] = time.sleep,
             out: Callable[[str], None] = print) -> BulkResult:
    """未処理ノート全件にいいねする。

    - 1 件成功するごとに state を保存するので途中終了後も再開できる。
    - 継続を許可するのは、対象ノートの削除・不存在が明確な
      NoteNotFoundError の場合のみ（失敗として記録して次へ進む）。
    - アクセス制限・認証・通信・一般APIエラー・未知レスポンス・
      API仕様変更が疑われる場合・原因不明のエラーでは即座に停止し、
      後続ノートへリクエストを送らない（成功分は保存済み）。
    """
    if not math.isfinite(delay) or delay < 0:
        raise UsageError("--delay は 0 以上の有限な数値を指定してください")
    # 状態ファイルの破損は、取得・送信より前に検出する
    done = state.load()
    notes = fetch_notes(client)
    targets, skipped_done, skipped_own = select_targets(
        notes, done, getattr(client, "user_id", None)
    )
    result = BulkResult(
        total_notes=len(notes),
        targets=len(targets),
        skipped_done=skipped_done,
        skipped_own=skipped_own,
    )
    out(f"ノート {result.total_notes} 件 / 対象 {result.targets} 件"
        f"（処理済みスキップ {skipped_done} 件、自分のノート {skipped_own} 件）")

    if dry_run:
        for note in targets:
            out(f"[dry-run] いいね対象: @{note_username(note)} {note.id} {getattr(note, 'text', '')!r}")
        out(f"[dry-run] {result.targets} 件にいいねする予定です（実際には送信していません）")
        return result

    if targets and confirm is not None:
        try:
            approved = confirm(len(targets))
        except EOFError:
            # 非対話実行で入力が無い場合は安全に中止する
            out("確認入力を受け取れないため中止しました（--yes で確認を省略できます）。")
            return result
        if not approved:
            out("中止しました。")
            return result

    for index, note in enumerate(targets):
        note_id = str(note.id)
        try:
            like_note(client, note_id)
        except NoteNotFoundError as exc:
            # ノート削除・不存在が明確な場合のみ記録して次へ進む
            result.failed += 1
            result.failures.append(f"@{note_username(note)} {note_id}: {exc}")
            out(f"失敗: @{note_username(note)} {note_id} - {exc}")
        except ToolError:
            # 制限・認証・通信・一般API・未知形式・不明は即停止。
            # 成功分は保存済みで、後続へはリクエストしない。
            raise
        else:
            state.mark_liked(note_id)  # 成功時のみ・1件ごとに保存
            result.succeeded += 1
            out(f"いいね: @{note_username(note)} {note_id}")
        if delay > 0 and index < len(targets) - 1:
            sleep(delay)

    out(f"完了: 成功 {result.succeeded} 件 / 失敗 {result.failed} 件 / "
        f"処理済みスキップ {result.skipped_done} 件")
    return result


# ---------------------------------------------------------------------------
# コマンド
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 万能APIラッパー
# ---------------------------------------------------------------------------

_SECRET_KEYS = {
    "password", "passwd", "sessionid", "session_id", "authorization",
    "access_token", "accesstoken", "cookie", "cookies", "csrf",
    "csrftoken", "x_csrftoken", "token", "auth_token", "refresh_token",
    "ig_did", "device_id", "uuid", "mid", "rur", "shbid", "shbts",
    "ds_user_id", "ig_nrcb", "datr",
}


def _is_secret_key(key: Any) -> bool:
    normalized = re.sub(r"[^a-z0-9]+", "_", str(key).strip().lower()).strip("_")
    return normalized in _SECRET_KEYS or "password" in normalized \
        or normalized.endswith("_token") or normalized == "token"


def _serialize(obj: Any, depth: int = 0) -> Any:
    """instagrapiの型をJSON化可能な形に変換する。秘密は含めない。"""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if depth > 4:
        return str(obj)
    if isinstance(obj, dict):
        return {str(k): _serialize(v, depth + 1) for k, v in obj.items()
                if not _is_secret_key(k)}
    if isinstance(obj, (list, tuple, set)):
        return [_serialize(v, depth + 1) for v in obj]
    if hasattr(obj, "model_dump"):
        try:
            return _serialize(obj.model_dump(), depth + 1)
        except Exception:
            pass
    if hasattr(obj, "__dict__"):
        return {k: _serialize(v, depth + 1) for k, v in vars(obj).items()
                if not k.startswith("_") and not _is_secret_key(k)}
    return str(obj)


def _require_id(value: Any, label: str = "ID") -> str:
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]{1,40}", text):
        raise UsageError(f"不正な{label}です: {value!r}（数字のみ）")
    return text


def _require_text(value: str, label: str = "テキスト") -> str:
    if not value or not value.strip():
        raise UsageError(f"{label}が空です。")
    return value


class InstagramAPI:
    """instagrapiクライアントの安全ラッパー。ライブラリとしてimport可能。

    全メソッドは例外を分類済みToolErrorに変換する。制限/challenge等は
    そのまま上位へ伝播し、呼び出し側は即停止すること。再試行はしない。
    変更操作の確認・dry-runはCLI層が担う。ライブラリ利用時は
    呼び出し側が内容確認を行うこと。
    """

    def __init__(self, client: Any) -> None:
        self.client = client

    @classmethod
    def from_env(cls, session_path: Path = DEFAULT_SESSION_PATH,
                 env: Optional[dict] = None) -> "InstagramAPI":
        """環境変数の認証情報でログインして生成する。"""
        return cls(login(session_path=session_path, env=env))

    def _call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        fn = getattr(self.client, method, None)
        if fn is None:
            raise ApiError(f"instagrapiに {method} がありません（未対応）。")
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as exc:
            raise classify_exception(exc) from exc

    def _bool(self, method: str, *args: Any, **kwargs: Any) -> bool:
        _validate_result(self._call(method, *args, **kwargs), method)
        return True

    def _mutate(self, method: str, *args: Any, **kwargs: Any) -> Any:
        """変更操作を実行し、戻り値を検証してから返す。"""
        return _validate_result(self._call(method, *args, **kwargs), method)

    # --- ノート ---
    def notes_list(self) -> list:
        return fetch_notes(self.client)

    def note_create(self, text: str, audience: int = 0) -> Any:
        _require_text(text, "ノート本文")
        try:
            from instagrapi.mixins.note import NoteAudience
            aud = NoteAudience(audience)
        except Exception:
            aud = audience  # モック環境ではそのまま渡す
        return self._mutate("create_note", text, aud)

    def note_delete(self, note_id: str) -> bool:
        return self._bool("delete_note", int(validate_note_id(note_id)))

    def note_like(self, note_id: str) -> dict:
        return like_note(self.client, note_id)

    def note_unlike(self, note_id: str) -> dict:
        return unlike_note(self.client, note_id)

    def note_reactions(self, note_id: str) -> dict:
        return _private_request(
            self.client, "notes/get_emoji_reactions/",
            {"_uuid": self.client.uuid, "note_id": validate_note_id(note_id)},
            "ノートリアクション一覧")

    def music_search(self, query: str) -> list:
        return self._call("search_music", _require_text(query, "検索語"))

    def note_create_music(self, track: Any, text: str = "") -> Any:
        """trackはsearch_musicの結果(Track)かdict。"""
        return self._mutate("create_music_note", track, text)

    # --- DM ---
    def dm_threads(self, amount: int = 20) -> list:
        return self._call("direct_threads", amount)

    def dm_thread(self, thread_id: str, amount: int = 20) -> Any:
        return self._call("direct_thread", int(_require_id(thread_id, "スレッドID")), amount)

    def dm_send(self, text: str, user_ids: Sequence[int] = (),
                thread_ids: Sequence[int] = ()) -> Any:
        _require_text(text, "DM本文")
        if not user_ids and not thread_ids:
            raise UsageError("送信先（user_idsかthread_ids）が必要です。")
        return self._mutate("direct_send", text,
                          user_ids=[int(_require_id(u, "ユーザーID")) for u in user_ids],
                          thread_ids=[int(_require_id(t, "スレッドID")) for t in thread_ids])

    def dm_react(self, thread_id: str, message_id: str, emoji: str = "❤") -> bool:
        return self._bool("direct_send_reaction",
                          int(_require_id(thread_id, "スレッドID")),
                          int(_require_id(message_id, "メッセージID")), emoji)

    def dm_unreact(self, thread_id: str, message_id: str, emoji: str = "❤") -> bool:
        return self._bool("direct_delete_reaction",
                          int(_require_id(thread_id, "スレッドID")),
                          int(_require_id(message_id, "メッセージID")), emoji)

    def dm_seen(self, thread_id: str) -> bool:
        return self._bool("direct_send_seen", int(_require_id(thread_id, "スレッドID")))

    def dm_search(self, query: str) -> list:
        return self._call("direct_search", _require_text(query, "検索語"))

    def dm_message_search(self, query: str) -> list:
        return self._call("direct_message_search", _require_text(query, "検索語"))

    # --- ストーリー ---
    def story_tray(self) -> dict:
        return self._call("get_reels_tray_feed")

    def stories_of(self, user_id: str, amount: Optional[int] = None) -> list:
        return self._call("user_stories", _require_id(user_id, "ユーザーID"), amount)

    def story_like(self, story_id: str) -> bool:
        return self._bool("story_like", _require_id(story_id, "ストーリーID"))

    def story_unlike(self, story_id: str) -> bool:
        return self._bool("story_unlike", _require_id(story_id, "ストーリーID"))

    def story_seen(self, story_ids: Sequence[str]) -> Any:
        if not story_ids:
            raise UsageError("ストーリーIDが必要です。")
        return self._mutate("story_seen",
                          [int(_require_id(s, "ストーリーID")) for s in story_ids])

    def story_upload_photo(self, path: Path, caption: str = "") -> Any:
        path = Path(path)
        if not path.is_file():
            raise UsageError(f"ファイルがありません: {path}")
        return self._mutate("photo_upload_to_story", path, caption)

    # --- 投稿・リール ---
    def media_info(self, media_id: str) -> Any:
        return self._call("media_info", _require_id(media_id, "メディアID"))

    def media_like(self, media_id: str) -> bool:
        return self._bool("media_like", _require_id(media_id, "メディアID"))

    def media_unlike(self, media_id: str) -> bool:
        return self._bool("media_unlike", _require_id(media_id, "メディアID"))

    def media_comment(self, media_id: str, text: str) -> Any:
        return self._mutate("media_comment", _require_id(media_id, "メディアID"),
                          _require_text(text, "コメント"))

    def media_comments(self, media_id: str, amount: int = 20) -> list:
        return self._call("media_comments", _require_id(media_id, "メディアID"), amount)

    def media_save(self, media_id: str) -> bool:
        return self._bool("media_save", _require_id(media_id, "メディアID"))

    def media_unsave(self, media_id: str) -> bool:
        return self._bool("media_unsave", _require_id(media_id, "メディアID"))

    def photo_upload(self, path: Path, caption: str = "") -> Any:
        path = Path(path)
        if not path.is_file():
            raise UsageError(f"ファイルがありません: {path}")
        return self._mutate("photo_upload", path, caption)

    def video_upload(self, path: Path, caption: str = "") -> Any:
        path = Path(path)
        if not path.is_file():
            raise UsageError(f"ファイルがありません: {path}")
        return self._mutate("video_upload", path, caption)

    def reel_upload(self, path: Path, caption: str = "") -> Any:
        path = Path(path)
        if not path.is_file():
            raise UsageError(f"ファイルがありません: {path}")
        return self._mutate("clip_upload", path, caption)

    # --- ユーザー ---
    def user_info(self, username: str) -> Any:
        return self._call("user_info_by_username", _require_text(username, "ユーザー名"))

    def user_id(self, username: str) -> str:
        return str(self._call("user_id_from_username",
                              _require_text(username, "ユーザー名")))

    def user_followers(self, user_id: str, amount: int = 0) -> dict:
        return self._call("user_followers", _require_id(user_id, "ユーザーID"),
                          amount=amount)

    def user_following(self, user_id: str, amount: int = 0) -> dict:
        return self._call("user_following", _require_id(user_id, "ユーザーID"),
                          amount=amount)

    def user_follow(self, user_id: str) -> bool:
        return self._bool("user_follow", _require_id(user_id, "ユーザーID"))

    def user_unfollow(self, user_id: str) -> bool:
        return self._bool("user_unfollow", _require_id(user_id, "ユーザーID"))

    def user_search(self, query: str) -> list:
        return self._call("search_users", _require_text(query, "検索語"))

    def user_medias(self, user_id: str, amount: int = 0) -> list:
        return self._call("user_medias", _require_id(user_id, "ユーザーID"), amount)

    # --- Instants（QuickSnap） ---
    def instants_list(self) -> dict:
        """受信中のInstants一覧。閲覧済みにはしない（seen mutationは呼ばない）。

        根拠: GraphQL IGQuickSnapGetQuickSnapsQuery / xdt_get_quick_snaps、
        MoonshotアプリID必須（実測報告あり）。doc_idはバージョン依存。
        """
        result = None
        for doc_id in INSTANTS_FEED_CLIENT_DOC_ID_CANDIDATES:
            try:
                result = self._call(
                    "private_graphql_www_request",
                    friendly_name=INSTANTS_FEED_FRIENDLY_NAME,
                    variables={"request": {}},
                    client_doc_id=doc_id,
                    extra_headers={"X-IG-App-ID": INSTANTS_APP_ID})
            except ApiError as exc:
                if "Failed to resolve client_doc_id" not in str(exc):
                    raise
                continue
            if isinstance(result, dict) and result.get("errors"):
                errors = result["errors"]
                messages = [str(e.get("message", e)) if isinstance(e, dict)
                            else str(e) for e in errors] \
                    if isinstance(errors, list) else [str(errors)]
                # doc_id解決失敗以外のエラー（制限・認証等）が混在したら
                # 次候補へ送らず、分類して即停止する
                others = [m for m in messages
                          if "Failed to resolve client_doc_id" not in m]
                if others:
                    classified = _classify_text("", " / ".join(others))
                    raise type(classified)(
                        f"Instants一覧取得に失敗しました: {classified}") from None
                continue
            break
        else:
            raise ApiError("Instants一覧取得に失敗しました: "
                           "client_doc_idを解決できません（doc_id変更の可能性）。")
        if not isinstance(result, dict):
            raise ApiError("Instants一覧の応答形式が想定と違います。")
        data = result.get("data")
        if not isinstance(data, dict):
            raise ApiError("Instants一覧の応答形式が想定と違います"
                           "（dataがオブジェクトではありません）。")
        feed = data.get("xdt_get_quick_snaps")
        if feed is None:
            for key, value in data.items():
                if "quick_snap" in key:
                    feed = value
                    break
        if feed is None:
            raise ApiError("Instants一覧が応答に含まれていません"
                           "（doc_id変更の可能性）。")
        return feed

    def instants_history(self, amount: int = 20,
                         end_cursor: Optional[str] = None) -> dict:
        """自分のInstants履歴（アーカイブ）。instagrapi quicksnap_history。"""
        if amount < 1:
            raise UsageError("--amount は1以上を指定してください。")
        return self._call("quicksnap_history", amount, end_cursor)

    def instants_send(self, path: Path, audience: str = "mutuals") -> dict:
        """画像をInstantsとして送信。audience: close_friends / mutuals。

        instagrapi quicksnap_send（photo_rupload →
        POST media/configure_to_quick_snap/）を使う。
        """
        path = Path(path)
        if not path.is_file():
            raise UsageError(f"ファイルがありません: {path}")
        mapped = INSTANTS_AUDIENCES.get(audience)
        if mapped is None:
            raise UsageError(
                f"宛先は close_friends か mutuals です: {audience!r}")
        return _validate_result(
            self._call("quicksnap_send", path, mapped), "Instants送信")

    def instants_delete(self, media_id: str) -> bool:
        """自分のInstantsを取り消す（undo）。instagrapi quicksnap_delete
        （POST media/{id}/soft_delete/）。"""
        return self._bool("quicksnap_delete",
                          _require_id(media_id, "InstantsメディアID"))

    # 未対応（エンドポイントの変数仕様が未確認のため推測実装しない）:
    # - 閲覧済み記録: IGQuickSnapUpdateSeenStateMutation の存在と
    #   doc_idは報告があるが、variables形式が未確認
    # - リアクション/いいね、スヌーズ: 実在確認できた情報なし

    # --- フィード/探索/通知/プロフィール ---
    def feed(self) -> dict:
        return self._call("get_timeline_feed")

    def explore(self) -> Any:
        return self._call("explore_page")

    def notifications(self) -> dict:
        return self._call("news_inbox_v1")

    def account_info(self) -> Any:
        return self._call("account_info")

    def profile_set_bio(self, biography: str) -> bool:
        return self._bool("account_set_biography", biography)

    def profile_edit(self, **data: Any) -> Any:
        allowed = {"biography", "external_url", "full_name", "username",
                   "email", "phone_number", "gender"}
        unknown = set(data) - allowed
        if unknown:
            raise UsageError(f"未対応の編集項目です: {sorted(unknown)}")
        if not data:
            raise UsageError("編集項目がありません。")
        return self._mutate("account_edit", **data)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _delay_type(value: str) -> float:
    try:
        delay = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"--delay は数値を指定してください: {value!r}") from None
    if not math.isfinite(delay) or delay < 0:
        raise argparse.ArgumentTypeError("--delay は0以上の有限な数値（nan/inf不可）")
    return delay


def _confirm(description: str, yes: bool, dry_run: bool,
             input_fn: Callable[[str], str] = input) -> bool:
    """変更操作の実行前確認。内容を表示してから聞く。"""
    print(f"実行内容: {description}")
    if dry_run:
        print("[dry-run] 送信していません。")
        return False
    if yes:
        return True
    try:
        answer = input_fn("実行しますか？ [y/N] ")
    except EOFError:
        print("入力がないため中止しました。")
        return False
    return answer.strip().lower() in ("y", "yes")


def _print_result(result: Any, out: Callable[[str], None] = print) -> None:
    out(json.dumps(_serialize(result), ensure_ascii=False, indent=2, default=str))


# 変更操作コマンド: (説明生成, 実行) をmain側で組み立てる
MUTATING = {
    "notes-create", "notes-delete", "notes-like", "notes-unlike",
    "notes-like-all", "notes-music-create",
    "dm-send", "dm-react", "dm-unreact", "dm-seen",
    "story-like", "story-unlike", "story-seen", "story-upload",
    "media-like", "media-unlike", "media-comment", "media-save",
    "media-unsave", "photo-upload", "video-upload", "reel-upload",
    "user-follow", "user-unfollow", "profile-bio", "profile-edit",
    "instants-send", "instants-delete",
}


def build_parser() -> argparse.ArgumentParser:
    common_after = argparse.ArgumentParser(add_help=False)
    common_after.add_argument("--state", type=Path, default=argparse.SUPPRESS)
    common_after.add_argument("--session", type=Path, default=argparse.SUPPRESS)
    mut = argparse.ArgumentParser(add_help=False)
    mut.add_argument("--dry-run", action="store_true", help="送信せず内容だけ表示")
    mut.add_argument("--yes", action="store_true", help="実行前確認を省略")

    parser = argparse.ArgumentParser(
        prog="instagram_api.py",
        description="Instagram万能APIツール（非公式API使用・自己責任）")
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE_PATH,
                        help="状態ファイル（既定 state.json）。後ろでも指定可")
    parser.add_argument("--session", type=Path, default=DEFAULT_SESSION_PATH,
                        help="セッションファイル（既定 session.json）。後ろでも指定可")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, help_text: str, mutating: bool = False) -> argparse.ArgumentParser:
        parents = [common_after, mut] if mutating else [common_after]
        return sub.add_parser(name, parents=parents, help=help_text)

    add("status", "いいね済みノート状態（ログイン不要）")
    add("notes-list", "ノート一覧")
    p = add("notes-create", "ノート投稿", True); p.add_argument("text")
    p = add("notes-delete", "ノート削除", True); p.add_argument("note_id")
    p = add("notes-like", "ノートにいいね", True); p.add_argument("note_id")
    p = add("notes-unlike", "ノートいいね解除", True); p.add_argument("note_id")
    p = add("notes-like-all", "未処理ノート全件いいね（内容確認推奨）", True)
    p.add_argument("--delay", type=_delay_type, default=DEFAULT_DELAY_SECONDS)
    p = add("notes-reactions", "ノートリアクション一覧"); p.add_argument("note_id")
    p = add("music-search", "音楽検索"); p.add_argument("query")
    p = add("notes-music-create", "音楽ノート投稿", True)
    p.add_argument("query", help="曲名検索語（先頭候補を使う）")
    p.add_argument("--text", default="")

    p = add("dm-threads", "DMスレッド一覧"); p.add_argument("--amount", type=int, default=20)
    p = add("dm-thread", "DM履歴"); p.add_argument("thread_id")
    p.add_argument("--amount", type=int, default=20)
    p = add("dm-send", "DM送信", True); p.add_argument("text")
    p.add_argument("--user-id", action="append", default=[])
    p.add_argument("--thread-id", action="append", default=[])
    p = add("dm-react", "DMリアクション", True)
    p.add_argument("thread_id"); p.add_argument("message_id")
    p.add_argument("--emoji", default="❤")
    p = add("dm-unreact", "DMリアクション解除", True)
    p.add_argument("thread_id"); p.add_argument("message_id")
    p.add_argument("--emoji", default="❤")
    p = add("dm-seen", "DM既読", True); p.add_argument("thread_id")
    p = add("dm-search", "DM相手検索"); p.add_argument("query")
    p = add("dm-message-search", "DMメッセージ検索"); p.add_argument("query")

    add("story-tray", "ストーリートレイ")
    p = add("story-user", "ユーザーのストーリー"); p.add_argument("user_id")
    p = add("story-like", "ストーリーいいね", True); p.add_argument("story_id")
    p = add("story-unlike", "ストーリーいいね解除", True); p.add_argument("story_id")
    p = add("story-seen", "ストーリー閲覧記録", True); p.add_argument("story_ids", nargs="+")
    p = add("story-upload", "ストーリー投稿（画像）", True)
    p.add_argument("path", type=Path); p.add_argument("--caption", default="")

    p = add("media-info", "投稿情報"); p.add_argument("media_id")
    p = add("media-comments", "コメント一覧"); p.add_argument("media_id")
    for name, h in (("media-like", "投稿いいね"), ("media-unlike", "投稿いいね解除"),
                    ("media-save", "投稿保存"), ("media-unsave", "投稿保存解除")):
        p = add(name, h, True); p.add_argument("media_id")
    p = add("media-comment", "コメント投稿", True)
    p.add_argument("media_id"); p.add_argument("text")
    for name, h in (("photo-upload", "画像投稿"), ("video-upload", "動画投稿"),
                    ("reel-upload", "リール投稿")):
        p = add(name, h, True); p.add_argument("path", type=Path)
        p.add_argument("--caption", default="")

    p = add("user-info", "ユーザー情報"); p.add_argument("username")
    p = add("user-followers", "フォロワー"); p.add_argument("user_id")
    p.add_argument("--amount", type=int, default=0)
    p = add("user-following", "フォロー中"); p.add_argument("user_id")
    p.add_argument("--amount", type=int, default=0)
    p = add("user-follow", "フォロー", True); p.add_argument("user_id")
    p = add("user-unfollow", "フォロー解除", True); p.add_argument("user_id")
    p = add("user-search", "ユーザー検索"); p.add_argument("query")
    p = add("user-medias", "ユーザーの投稿"); p.add_argument("user_id")
    p.add_argument("--amount", type=int, default=0)

    add("instants-list", "受信中のInstants一覧（閲覧済みにしない）")
    p = add("instants-history", "自分のInstants履歴（アーカイブ）")
    p.add_argument("--amount", type=int, default=20)
    p.add_argument("--cursor", default=None, help="続き取得用end_cursor")
    p = add("instants-send", "Instants送信（画像）", True)
    p.add_argument("path", type=Path)
    p.add_argument("--audience", choices=["close_friends", "mutuals"],
                   default="mutuals",
                   help="close_friends=親しい友達 / mutuals=相互フォロー")
    p = add("instants-delete", "自分のInstants取り消し（undo）", True)
    p.add_argument("media_id")

    add("feed", "タイムラインフィード")
    add("explore", "探索ページ")
    add("notifications", "通知")
    add("account-info", "自分のアカウント情報")
    p = add("profile-bio", "プロフィール文変更", True); p.add_argument("biography")
    p = add("profile-edit", "プロフィール編集", True)
    p.add_argument("--full-name"); p.add_argument("--external-url")
    p.add_argument("--biography")
    return parser


def _describe(args: argparse.Namespace) -> str:
    parts = [args.command]
    for attr in ("note_id", "thread_id", "message_id", "story_id", "story_ids",
                 "media_id", "user_id", "text", "biography", "full_name",
                 "external_url", "caption", "emoji", "path", "query",
                 "audience", "delay"):
        value = getattr(args, attr, None)
        if value is not None and value != []:
            parts.append(f"{attr}={value!r}")
    return " ".join(parts)


def _validate_args(args: argparse.Namespace) -> None:
    """ログイン前に引数を検証する。"""
    # ノートIDは桁数含めログイン前に検証する（他IDと統一）
    if getattr(args, "note_id", None) is not None:
        validate_note_id(args.note_id)
    for attr, label in (("thread_id", "スレッドID"),
                        ("message_id", "メッセージID"), ("story_id", "ストーリーID"),
                        ("media_id", "メディアID"), ("user_id", "ユーザーID")):
        value = getattr(args, attr, None)
        if isinstance(value, list):
            for v in value:
                _require_id(v, label)
        elif value is not None:
            _require_id(value, label)
    for sid in getattr(args, "story_ids", []) or []:
        _require_id(sid, "ストーリーID")
    amount = getattr(args, "amount", None)
    if amount is not None:
        if amount < 0:
            raise UsageError("--amount は0以上を指定してください。")
        if args.command in ("dm-threads", "dm-thread", "instants-history") \
                and amount < 1:
            raise UsageError("--amount は1以上を指定してください。")
    path = getattr(args, "path", None)
    if path is not None and not Path(path).is_file():
        raise UsageError(f"ファイルがありません: {path}")
    if args.command == "dm-send" and not args.user_id and not args.thread_id:
        raise UsageError("--user-id か --thread-id が必要です。")
    if args.command == "profile-edit" and all(
            getattr(args, a) is None
            for a in ("full_name", "external_url", "biography")):
        raise UsageError("編集項目を指定してください。")


def _execute(api: InstagramAPI, args: argparse.Namespace,
             state: StateStore) -> Any:
    """コマンドを実行して結果を返す。"""
    c = args.command
    if c == "notes-list":
        return [{"id": str(n.id), "user": note_username(n),
                 "text": getattr(n, "text", "")} for n in api.notes_list()]
    if c == "notes-create":
        return api.note_create(args.text)
    if c == "notes-delete":
        return api.note_delete(args.note_id)
    if c == "notes-like":
        state.load()
        result = _validate_result(api.note_like(args.note_id), "ノートいいね")
        state.mark_liked(args.note_id)  # 成功確認後にのみ記録
        return result
    if c == "notes-unlike":
        state.load()
        result = _validate_result(api.note_unlike(args.note_id), "ノートいいね解除")
        state.mark_unliked(args.note_id)
        return result
    if c == "notes-like-all":
        result = like_all(api.client, state, dry_run=False,
                          delay=args.delay, confirm=None)
        return {"succeeded": result.succeeded, "failed": result.failed,
                "skipped_done": result.skipped_done,
                "skipped_own": result.skipped_own, "failures": result.failures}
    if c == "notes-reactions":
        return api.note_reactions(args.note_id)
    if c == "music-search":
        return api.music_search(args.query)
    if c == "notes-music-create":
        tracks = api.music_search(args.query)
        if not tracks:
            raise ApiError("曲が見つかりませんでした。")
        return api.note_create_music(tracks[0], args.text)
    if c == "dm-threads":
        return [{"id": str(t.id), "users": [u.username for u in t.users]}
                for t in api.dm_threads(args.amount)]
    if c == "dm-thread":
        thread = api.dm_thread(args.thread_id, args.amount)
        return [{"id": str(m.id), "user_id": str(m.user_id),
                 "type": m.item_type, "text": m.text}
                for m in thread.messages]
    if c == "dm-send":
        return api.dm_send(args.text,
                           user_ids=[int(u) for u in args.user_id],
                           thread_ids=[int(t) for t in args.thread_id])
    if c == "dm-react":
        return api.dm_react(args.thread_id, args.message_id, args.emoji)
    if c == "dm-unreact":
        return api.dm_unreact(args.thread_id, args.message_id, args.emoji)
    if c == "dm-seen":
        return api.dm_seen(args.thread_id)
    if c == "dm-search":
        return api.dm_search(args.query)
    if c == "dm-message-search":
        return api.dm_message_search(args.query)
    if c == "story-tray":
        return api.story_tray()
    if c == "story-user":
        return api.stories_of(args.user_id)
    if c == "story-like":
        return api.story_like(args.story_id)
    if c == "story-unlike":
        return api.story_unlike(args.story_id)
    if c == "story-seen":
        return api.story_seen(args.story_ids)
    if c == "story-upload":
        return api.story_upload_photo(args.path, args.caption)
    if c == "media-info":
        return api.media_info(args.media_id)
    if c == "media-comments":
        return api.media_comments(args.media_id)
    if c == "media-like":
        return api.media_like(args.media_id)
    if c == "media-unlike":
        return api.media_unlike(args.media_id)
    if c == "media-comment":
        return api.media_comment(args.media_id, args.text)
    if c == "media-save":
        return api.media_save(args.media_id)
    if c == "media-unsave":
        return api.media_unsave(args.media_id)
    if c == "photo-upload":
        return api.photo_upload(args.path, args.caption)
    if c == "video-upload":
        return api.video_upload(args.path, args.caption)
    if c == "reel-upload":
        return api.reel_upload(args.path, args.caption)
    if c == "user-info":
        return api.user_info(args.username)
    if c == "user-followers":
        return api.user_followers(args.user_id, args.amount)
    if c == "user-following":
        return api.user_following(args.user_id, args.amount)
    if c == "user-follow":
        return api.user_follow(args.user_id)
    if c == "user-unfollow":
        return api.user_unfollow(args.user_id)
    if c == "user-search":
        return api.user_search(args.query)
    if c == "user-medias":
        return api.user_medias(args.user_id, args.amount)
    if c == "instants-list":
        return api.instants_list()
    if c == "instants-history":
        return api.instants_history(args.amount, args.cursor)
    if c == "instants-send":
        return api.instants_send(args.path, args.audience)
    if c == "instants-delete":
        return api.instants_delete(args.media_id)
    if c == "feed":
        return api.feed()
    if c == "explore":
        return api.explore()
    if c == "notifications":
        return api.notifications()
    if c == "account-info":
        return api.account_info()
    if c == "profile-bio":
        return api.profile_set_bio(args.biography)
    if c == "profile-edit":
        data = {k: getattr(args, k) for k in
                ("full_name", "external_url", "biography")
                if getattr(args, k) is not None}  # 空文字でのクリアを許可
        return api.profile_edit(**data)
    raise UsageError(f"不明なコマンドです: {c}")


def main(argv: Optional[Sequence[str]] = None,
         api_factory: Optional[Callable[[Path], InstagramAPI]] = None,
         input_fn: Callable[[str], str] = input) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if Path(args.state).resolve() == Path(args.session).resolve():
        parser.error("--state と --session に同じファイルは指定できません")
    state = StateStore(args.state)
    try:
        if args.command == "status":
            liked = state.load()
            print(f"処理済み（いいね済み）: {len(liked)} 件")
            for note_id in sorted(liked):
                print(note_id)
            return EXIT_OK
        _validate_args(args)
        if args.command in ("notes-like", "notes-unlike", "notes-like-all"):
            state.load()  # 破損は送信前に検出
        factory = api_factory or (
            lambda session: InstagramAPI.from_env(session_path=session))
        # notes-like-all / notes-music-create は対象件数・曲を
        # 確認前に表示するため、取得（読み取り）後に確認する
        if args.command == "notes-like-all":
            api = factory(args.session)
            def confirm_count(count: int) -> bool:
                return _confirm(
                    f"notes-like-all 対象 {count} 件 delay={args.delay!r}",
                    yes=args.yes, dry_run=False, input_fn=input_fn)
            bulk = like_all(api.client, state, dry_run=args.dry_run,
                            delay=args.delay,
                            confirm=None if args.yes else confirm_count)
            _print_result({"succeeded": bulk.succeeded, "failed": bulk.failed,
                           "skipped_done": bulk.skipped_done,
                           "skipped_own": bulk.skipped_own,
                           "failures": bulk.failures})
            # 部分失敗でも終了コードは非0
            return EXIT_API if bulk.failed else EXIT_OK
        if args.command == "notes-music-create":
            api = factory(args.session)
            tracks = api.music_search(args.query)
            if not tracks:
                raise ApiError("曲が見つかりませんでした。")
            track = tracks[0]
            label = _serialize(track)
            if not _confirm(
                    f"notes-music-create query={args.query!r} "
                    f"text={args.text!r} track={label!r}",
                    yes=args.yes, dry_run=args.dry_run, input_fn=input_fn):
                return EXIT_OK
            _print_result(api.note_create_music(track, args.text))
            return EXIT_OK
        if args.command in MUTATING:
            if not _confirm(_describe(args), yes=args.yes,
                            dry_run=args.dry_run, input_fn=input_fn):
                return EXIT_OK
        api = factory(args.session)
        result = _execute(api, args, state)
        _print_result(result)
        return EXIT_OK
    except ToolError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print(f"中断しました。記録済みの成功分は {args.state} に保存されていますが、"
              "送信直後で未記録の分がある可能性があります。",
              file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
