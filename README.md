# Instagram万能APIツール

非公式ライブラリ [instagrapi](https://github.com/subzeroid/instagrapi) 経由で
Instagramの非公開APIを使うライブラリ+CLI。公式APIに無いノートいいね等を含む。
**利用は自己責任。アカウント制限・凍結のリスクがある。**
制限/challengeを検出したら即停止し、制限回避・検知回避・プロキシ切り替えは行わない。

## インストール

```bash
pip install -r requirements.txt
export IG_USERNAME=your_username
export IG_PASSWORD='...'        # または IG_PASSWORD_FILE=/path/to/password.txt
```

パスワードをソースやGitに書かないこと。セッションは `session.json`（権限600）、
いいね済みノートは `state.json`（権限600）に保存される。

## ライブラリとして使う

```python
from instagram_api import InstagramAPI

api = InstagramAPI.from_env()          # 環境変数でログイン（セッション再利用）
notes = api.notes_list()
api.note_like(str(notes[0].id))
api.dm_send("こんにちは", user_ids=[12345])
```

主なメソッド: `notes_list/note_create/note_delete/note_like/note_unlike/
note_reactions/music_search/note_create_music`、`dm_threads/dm_thread/dm_send/
dm_react/dm_unreact/dm_seen/dm_search/dm_message_search`、
`story_tray/stories_of/story_like/story_unlike/story_seen/story_upload_photo`、
`media_info/media_like/media_unlike/media_comment/media_comments/media_save/
media_unsave/photo_upload/video_upload/reel_upload`、
`user_info/user_followers/user_following/user_follow/user_unfollow/user_search/
user_medias`、`instants_list/instants_history/instants_send/instants_delete`、
`feed/explore/notifications/account_info/profile_set_bio/profile_edit`。

例外は分類済み: `AuthError/NetworkError/ApiError/RateLimitError/StateError/UsageError`。
制限・challenge時は再試行せず即停止すること。

## CLI

変更操作は実行前に内容を表示して確認する。`--yes` で確認省略、
`--dry-run` で送信せず内容だけ表示。`--state`/`--session` は
サブコマンドの前後どちらでも指定できる。

```bash
python instagram_api.py status                     # いいね済み状態（ログイン不要）
python instagram_api.py notes-list
python instagram_api.py notes-create "テキスト"
python instagram_api.py notes-delete <note_id>
python instagram_api.py notes-like <note_id> [--dry-run] [--yes]
python instagram_api.py notes-unlike <note_id>
python instagram_api.py notes-like-all [--delay 3] # 内容確認してから推奨
python instagram_api.py notes-reactions <note_id>
python instagram_api.py music-search "曲名"
python instagram_api.py notes-music-create "曲名" --text "テキスト"

python instagram_api.py dm-threads [--amount 20]
python instagram_api.py dm-thread <thread_id>
python instagram_api.py dm-send "本文" --user-id 12345
python instagram_api.py dm-send "本文" --thread-id 67890
python instagram_api.py dm-react <thread_id> <message_id> [--emoji ❤]
python instagram_api.py dm-unreact <thread_id> <message_id>
python instagram_api.py dm-seen <thread_id>
python instagram_api.py dm-search "検索語"
python instagram_api.py dm-message-search "検索語"

python instagram_api.py story-tray
python instagram_api.py story-user <user_id>
python instagram_api.py story-like <story_id>
python instagram_api.py story-unlike <story_id>
python instagram_api.py story-seen <story_id> [<story_id>...]
python instagram_api.py story-upload photo.jpg [--caption ""]

python instagram_api.py media-info <media_id>
python instagram_api.py media-comments <media_id>
python instagram_api.py media-like <media_id>
python instagram_api.py media-unlike <media_id>
python instagram_api.py media-comment <media_id> "コメント"
python instagram_api.py media-save <media_id>
python instagram_api.py media-unsave <media_id>
python instagram_api.py photo-upload photo.jpg [--caption ""]
python instagram_api.py video-upload video.mp4 [--caption ""]
python instagram_api.py reel-upload video.mp4 [--caption ""]

python instagram_api.py user-info <username>
python instagram_api.py user-followers <user_id> [--amount 0]
python instagram_api.py user-following <user_id> [--amount 0]
python instagram_api.py user-follow <user_id>
python instagram_api.py user-unfollow <user_id>
python instagram_api.py user-search "検索語"
python instagram_api.py user-medias <user_id> [--amount 0]

python instagram_api.py instants-list              # 受信中一覧（閲覧済みにしない）
python instagram_api.py instants-history [--amount 20] [--cursor CURSOR]
python instagram_api.py instants-send photo.jpg [--audience close_friends|mutuals]
python instagram_api.py instants-delete <media_id> # 取り消し（undo）

python instagram_api.py feed
python instagram_api.py explore
python instagram_api.py notifications
python instagram_api.py account-info
python instagram_api.py profile-bio "自己紹介文"
python instagram_api.py profile-edit [--full-name "名前"] [--external-url URL] [--biography "文"]
```

## 安全設計

- 制限（429等）・challenge・checkpoint・2FA・通信障害では即停止。再ログインは
  セッション期限切れが明確な場合のみ合計1回。保存セッションのユーザー名が
  IG_USERNAMEと違う場合も停止する（旧アカウントでの誤操作防止）。
- 変更操作の戻り値は厳密に検証し、False/None/空/エラー付き応答を
  成功扱いしない。確認プロンプトには対象・内容（曲名・対象件数含む）を表示。
  notes-like-allの部分失敗は終了コード5。
- 状態ファイルは成功時のみ1件ごとアトミック保存。破損時はバックアップして
  エラーにし、自動初期化しない。破損検証は送信前に行う。
- パスワード・セッションをログに出さない。session/stateは作成時点から600。
- 不正な引数はログイン前に弾く。終了コード: 0成功 1一般 2引数 3認証
  4通信 5API 6制限 7状態ファイル。

## Instants（QuickSnap）について

2026-05-13開始の消える写真。親しい友達/相互フォロー宛て、閲覧後消滅・24時間。
実装は実在確認できたエンドポイントのみ:

- 受信一覧: GraphQL `IGQuickSnapGetQuickSnapsQuery`
  （root field `xdt_get_quick_snaps`、MoonshotアプリID必須の実測報告あり。
  client_doc_idはバージョン依存で変わり得る。現行値は
  instagram-persisted-query-diff diff 1586（457.0.0.55.73）由来で、
  解決失敗時のみ旧候補へフォールバックする）。一覧取得では閲覧済みにしない
- 履歴/アーカイブ: instagrapi `quicksnap_history`
  （`IGQuickSnapGetHistoryPaginatedQuery`）
- 送信: instagrapi `quicksnap_send`（画像アップロード →
  `POST media/configure_to_quick_snap/`）。宛先 `besties`=親しい友達 /
  `mutual_followers`=相互フォロー
- 取り消し: instagrapi `quicksnap_delete`
  （`POST media/{id}/soft_delete/`）

## 未対応

- Instantsの閲覧済み記録（`IGQuickSnapUpdateSeenStateMutation` の存在は
  報告があるがvariables形式が未確認のため推測実装しない）、
  Instantsへのリアクション/いいね、スヌーズ（実在確認できた情報なし）
- ストーリーへの絵文字リアクション（instagrapiに該当メソッドなし。
  いいね/閲覧記録は対応）
- 初回ログイン時の本人確認コード入力（アプリ等で確認後に再実行）
- ライブ配信、広告、ショッピング等のinstagrapi未対応領域

## テスト

実アカウントに接続しないモックテスト:

```bash
python3 -m unittest test_instagram_api -v
```
