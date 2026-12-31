import os
import tempfile
import secrets
from functools import wraps
from flask import Flask, render_template, request, jsonify, session
from instagram_api import InstagramAPI, ToolError

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32)

api_instance = None


def api_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if api_instance is None:
            return jsonify({"error": "Instagramにログインしてください"}), 401
        try:
            return func(*args, **kwargs)
        except ToolError as e:
            return jsonify({"error": str(e)}), 400
        except Exception:
            app.logger.exception("Instagram API error")
            return jsonify({"error": "処理中にエラーが発生しました"}), 500
    return wrapper


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/login", methods=["POST"])
def login():
    global api_instance

    data = request.get_json(silent=True) or {}
    username = data.get("username", "").strip()
    password = data.get("password", "")

    if not username or not password:
        return jsonify({"error": "ユーザー名とパスワードを入力してください"}), 400

    try:
        session_path = os.path.join(
            tempfile.gettempdir(),
            "instagram-manager-session.json"
        )

        api_instance = InstagramAPI.from_env(
            env={
                "IG_USERNAME": username,
                "IG_PASSWORD": password
            },
            session_path=session_path
        )

        account = api_instance.account_info()
        session["logged_in"] = True

        return jsonify({
            "success": True,
            "account": serialize(account)
        })

    except Exception:
        api_instance = None
        app.logger.exception("Instagram login failed")
        return jsonify({
            "error": "ログインできませんでした。認証情報やInstagram側の状態を確認してください。"
        }), 401


@app.route("/api/logout", methods=["POST"])
def logout():
    global api_instance
    api_instance = None
    session.clear()
    return jsonify({"success": True})


def serialize(value):
    if value is None:
        return None
    if isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return [serialize(item) for item in value]
    if isinstance(value, dict):
        return {str(k): serialize(v) for k, v in value.items()}
    if hasattr(value, "dict"):
        return serialize(value.dict())
    if hasattr(value, "__dict__"):
        return serialize({
            k: v for k, v in vars(value).items()
            if not k.startswith("_")
        })
    return str(value)


@app.route("/api/feed")
@api_required
def feed():
    return jsonify(serialize(api_instance.feed()))


@app.route("/api/explore")
@api_required
def explore():
    return jsonify(serialize(api_instance.explore()))


@app.route("/api/notifications")
@api_required
def notifications():
    return jsonify(serialize(api_instance.notifications()))


@app.route("/api/account")
@api_required
def account():
    return jsonify(serialize(api_instance.account_info()))


@app.route("/api/notes")
@api_required
def notes():
    return jsonify(serialize(api_instance.notes_list()))


@app.route("/api/threads")
@api_required
def threads():
    return jsonify(serialize(api_instance.dm_threads()))


@app.route("/api/thread/<thread_id>")
@api_required
def thread(thread_id):
    return jsonify(serialize(api_instance.dm_thread(thread_id)))


@app.route("/api/search")
@api_required
def search():
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"error": "検索ワードを入力してください"}), 400
    return jsonify(serialize(api_instance.user_search(query)))


@app.route("/api/action/<action>", methods=["POST"])
@api_required
def action(action):
    data = request.get_json(silent=True) or {}
    media_id = data.get("media_id")
    user_id = data.get("user_id")
    text = data.get("text", "")

    actions = {
        "like": lambda: api_instance.media_like(media_id),
        "unlike": lambda: api_instance.media_unlike(media_id),
        "save": lambda: api_instance.media_save(media_id),
        "unsave": lambda: api_instance.media_unsave(media_id),
        "follow": lambda: api_instance.user_follow(user_id),
        "unfollow": lambda: api_instance.user_unfollow(user_id),
        "comment": lambda: api_instance.media_comment(media_id, text),
        "send": lambda: api_instance.dm_send(
            text,
            thread_ids=[data["thread_id"]]
        ),
        "seen": lambda: api_instance.dm_seen(data["thread_id"]),
    }

    if action not in actions:
        return jsonify({"error": "不明な操作です"}), 404

    if action in ("like", "unlike", "save", "unsave", "comment") and not media_id:
        return jsonify({"error": "投稿IDが必要です"}), 400

    if action in ("follow", "unfollow") and not user_id:
        return jsonify({"error": "ユーザーIDが必要です"}), 400

    if action in ("comment", "send") and not text.strip():
        return jsonify({"error": "文章を入力してください"}), 400

    if action in ("send", "seen") and not data.get("thread_id"):
        return jsonify({"error": "DMのスレッドIDが必要です"}), 400

    return jsonify(serialize(actions[action]()))


@app.route("/api/upload", methods=["POST"])
@api_required
def upload():
    file = request.files.get("file")
    caption = request.form.get("caption", "")

    if not file or not file.filename:
        return jsonify({"error": "画像ファイルを選択してください"}), 400

    suffix = os.path.splitext(file.filename)[1].lower()
    if suffix not in (".jpg", ".jpeg", ".png"):
        return jsonify({"error": "JPEGまたはPNG画像を選択してください"}), 400

    path = None
    try:
        with tempfile.NamedTemporaryFile(
            suffix=suffix,
            delete=False
        ) as temp:
            path = temp.name
            file.save(path)

        result = api_instance.photo_upload(path, caption)
        return jsonify(serialize(result))

    except Exception:
        app.logger.exception("Upload failed")
        return jsonify({"error": "投稿に失敗しました"}), 400

    finally:
        if path and os.path.exists(path):
            os.remove(path)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)
