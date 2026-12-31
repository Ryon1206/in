const content = document.getElementById("content");
const login = document.getElementById("login");
const app = document.getElementById("app");
const loginForm = document.getElementById("loginForm");
const loginError = document.getElementById("loginError");
const title = document.getElementById("title");

const pages = {
    feed: "ホーム",
    search: "検索",
    explore: "発見",
    threads: "メッセージ",
    notifications: "通知",
    notes: "ノート",
    create: "作成",
    account: "プロフィール"
};

async function request(url, options = {}) {
    const response = await fetch(url, {
        ...options,
        headers: {
            ...(options.body instanceof FormData ? {} : {
                "Content-Type": "application/json"
            }),
            ...options.headers
        }
    });

    const data = await response.json();

    if (!response.ok) {
        throw new Error(data.error || "通信に失敗しました");
    }

    return data;
}

function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
}

function getUser(data) {
    return data?.user || data?.owner || data?.media?.user || data;
}

function getImage(data) {
    const candidates =
        data?.image_versions2?.candidates ||
        data?.image_versions?.candidates ||
        data?.thumbnail_resources;

    if (Array.isArray(candidates) && candidates.length) {
        return candidates[0].url;
    }

    return data?.profile_pic_url ||
        data?.profile_picture_url ||
        data?.thumbnail_url ||
        null;
}

function createImage(url, className = "") {
    if (!url) return null;

    const img = document.createElement("img");
    img.src = url;
    img.alt = "";
    img.loading = "lazy";
    img.className = className;
    return img;
}

function renderUser(data) {
    const user = getUser(data);
    const card = element("div", undefined, "card profile");

    const image = createImage(getImage(user), "avatar-image");
    if (image) card.appendChild(image);
    else card.appendChild(element("div", "◎", "avatar"));

    const info = element("div");
    info.appendChild(element("strong", user.username || "ユーザー"));
    if (user.full_name) {
        info.appendChild(element("p", user.full_name));
    }

    card.appendChild(info);
    return card;
}

function renderMedia(data) {
    const media = data.media_or_ad || data.media || data;
    const user = media.user || {};
    const card = element("article", undefined, "card post");

    const header = element("div", undefined, "post-header");
    const avatar = createImage(getImage(user), "post-avatar");

    if (avatar) header.appendChild(avatar);

    header.appendChild(element(
        "strong",
        user.username || "ユーザー"
    ));

    card.appendChild(header);

    const image = createImage(getImage(media), "post-image");
    if (image) card.appendChild(image);

    const caption = media.caption?.text ||
        media.caption_text ||
        "";

    if (caption) {
        card.appendChild(element("p", caption, "post-caption"));
    }

    const stats = [];
    if (media.like_count !== undefined) {
        stats.push("♡ " + media.like_count);
    }
    if (media.comment_count !== undefined) {
        stats.push("コメント " + media.comment_count);
    }

    if (stats.length) {
        card.appendChild(element("p", stats.join("　"), "post-stats"));
    }

    if (!image && !caption && !stats.length) {
        card.appendChild(element(
            "pre",
            JSON.stringify(data, null, 2),
            "result"
        ));
    }

    return card;
}

function renderItem(data) {
    if (!data || typeof data !== "object") {
        return element("div", String(data), "card");
    }

    const user = getUser(data);

    if (
        user &&
        (user.username || user.full_name) &&
        !data.media_or_ad &&
        !data.image_versions2
    ) {
        return renderUser(data);
    }

    return renderMedia(data);
}

function showData(data, page) {
    content.innerHTML = "";

    if (page === "account") {
        content.appendChild(renderUser(data));
        return;
    }

    let items = [];

    if (Array.isArray(data)) {
        items = data;
    } else if (Array.isArray(data?.items)) {
        items = data.items;
    } else if (Array.isArray(data?.feed_items)) {
        items = data.feed_items;
    } else if (Array.isArray(data?.users)) {
        items = data.users;
    } else if (Array.isArray(data?.threads)) {
        items = data.threads;
    }

    if (items.length) {
        items.forEach(item => {
            content.appendChild(renderItem(item));
        });
        return;
    }

    const card = element("div", undefined, "card");
    card.appendChild(element(
        "pre",
        JSON.stringify(data, null, 2),
        "result"
    ));
    content.appendChild(card);
}

function showError(error) {
    content.innerHTML = "";
    content.appendChild(
        element("div", error.message || "エラーが発生しました", "card")
    );
}

async function loadPage(page) {
    title.textContent = pages[page] || "Instagram";
    content.innerHTML = "";

    try {
        if (page === "create") {
            showUpload();
            return;
        }

        if (page === "search") {
            showSearch();
            return;
        }

        const endpoints = {
            feed: "/api/feed",
            explore: "/api/explore",
            notifications: "/api/notifications",
            account: "/api/account",
            notes: "/api/notes",
            threads: "/api/threads"
        };

        const data = await request(endpoints[page]);
        showData(data, page);
    } catch (error) {
        showError(error);
    }
}

function showSearch() {
    content.innerHTML = "";

    const card = element("div", undefined, "card");
    const input = element("input");
    input.placeholder = "ユーザー名を検索";

    const button = element("button", "検索", "action-button");

    button.onclick = async () => {
        const query = input.value.trim();
        if (!query) return;

        try {
            const data = await request(
                "/api/search?q=" + encodeURIComponent(query)
            );
            showData(data, "search");
        } catch (error) {
            showError(error);
        }
    };

    card.append(input, button);
    content.appendChild(card);
}

function showUpload() {
    content.innerHTML = "";

    const card = element("div", undefined, "card");
    card.appendChild(element("h3", "写真を投稿"));

    const file = element("input");
    file.type = "file";
    file.accept = "image/jpeg,image/png";

    const caption = element("textarea");
    caption.placeholder = "キャプションを入力";

    const button = element("button", "投稿", "action-button");

    button.onclick = async () => {
        if (!file.files.length) {
            alert("写真を選択してください");
            return;
        }

        const form = new FormData();
        form.append("file", file.files[0]);
        form.append("caption", caption.value);

        button.disabled = true;

        try {
            const data = await request("/api/upload", {
                method: "POST",
                body: form
            });
            showData(data, "upload");
        } catch (error) {
            showError(error);
        } finally {
            button.disabled = false;
        }
    };

    card.append(file, caption, button);
    content.appendChild(card);
}

loginForm.addEventListener("submit", async event => {
    event.preventDefault();

    loginError.textContent = "ログイン中...";

    const username = document.getElementById("username").value;
    const password = document.getElementById("password").value;

    try {
        await request("/api/login", {
            method: "POST",
            body: JSON.stringify({ username, password })
        });

        login.classList.add("hidden");
        app.classList.remove("hidden");
        loginError.textContent = "";

        await loadPage("feed");
    } catch (error) {
        loginError.textContent = error.message;
    }
});

document.querySelectorAll("nav button").forEach(button => {
    button.addEventListener("click", () => {
        loadPage(button.dataset.page);
    });
});

document.getElementById("logout").addEventListener("click", async () => {
    try {
        await request("/api/logout", { method: "POST" });
    } catch (error) {
        console.error(error);
    }

    app.classList.add("hidden");
    login.classList.remove("hidden");
    loginForm.reset();
    content.innerHTML = "";
});
