function login() {
    const username = document.getElementById("username").value;
    const password = document.getElementById("password").value;

    if (!username || !password) {
        document.getElementById("login-message").textContent =
            "入力してください";
        return;
    }

    // 現在は画面確認用の仮ログイン
    document.getElementById("login-screen").style.display = "none";
    document.getElementById("home-screen").style.display = "flex";
}

function showPage(page) {
    document.getElementById("page-title").textContent = page;
}
