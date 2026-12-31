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

function showError(error) {
    content.innerHTML = "";
    const box = document.createElement("div");
    box.className = "card";
    box.textContent = error.message || "エラーが発生しました";
    content.appendChild(box);
}

function showData(data) {
    content.innerHTML = "";

    const card = document.createElement("div");
    card.className = "card";

    const result = document.createElement("pre");
    result.className = "result";
    result.textContent = JSON.stringify(data, null, 2);

    card.appendChild(result);
    content.appendChild(card);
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
        showData(data);
    } catch (error) {
        showError(error);
    }
}

function showSearch() {
    const card = document.createElement("div");
    card.className = "card";

    const input = document.createElement("input");
    input.placeholder = "ユーザー名などを検索";

    const button = document.createElement("button");
    button.className = "action-button";
    button.textContent = "検索";

    button.onclick = async () => {
        const query = input.value.trim();
        if (!query) return;

        try {
            const data = await request(
                "/api/search?q=" + encodeURIComponent(query)
            );
            showData(data);
        } catch (error) {
            showError(error);
        }
    };

    card.append(input, button);
    content.appendChild(card);
}

function showUpload() {
    const card = document.createElement("div");
    card.className = "card";

    const heading = document.createElement("h3");
    heading.textContent = "写真を投稿";

    const file = document.createElement("input");
    file.type = "file";
    file.accept = "image/*";

    const caption = document.createElement("textarea");
    caption.placeholder = "キャプションを入力";

    const button = document.createElement("button");
    button.className = "action-button";
    button.textContent = "投稿";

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

            showData(data);
        } catch (error) {
            showError(error);
        } finally {
            button.disabled = false;
        }
    };

    card.append(heading, file, caption, button);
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
