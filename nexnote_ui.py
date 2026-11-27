"""
Janela "Conectar ao NexNote" do NexFlow.

Pede e-mail e senha da conta do NexNote (a mesma do celular, do tablet e do site).
A senha só é usada para entrar: o que fica guardado é o token da sessão.
"""

import threading
import tkinter as tk
from typing import Any, Callable, Dict

import nexnote_bridge


def open_nexnote_login(
    root: tk.Tk,
    config: Dict[str, Any],
    on_success: Callable[[], None],
    palette: Any,
) -> None:
    bg = palette.BG_MAIN
    card = palette.BG_CARD
    field = palette.BG_INPUT
    accent = palette.ACCENT
    cream = palette.CREAM
    muted = palette.TEXT_SECONDARY

    win = tk.Toplevel(root)
    win.title("Conectar ao NexNote")
    win.configure(bg=bg)
    win.resizable(False, False)
    win.transient(root)
    w, h = 380, 300
    x = root.winfo_rootx() + max(0, (root.winfo_width() - w) // 2)
    y = root.winfo_rooty() + max(0, (root.winfo_height() - h) // 3)
    win.geometry(f"{w}x{h}+{x}+{y}")

    box = tk.Frame(win, bg=card, padx=20, pady=18, highlightthickness=1, highlightbackground=palette.BORDER_COL)
    box.pack(fill="both", expand=True, padx=14, pady=14)

    tk.Label(box, text="Conectar ao NexNote", font=("Segoe UI Semibold", 12), fg=cream, bg=card).pack(anchor="w")
    tk.Label(
        box,
        text="Use a mesma conta do app e do site. Depois, Alt + N\nsalva o que você falar como nota.",
        font=("Segoe UI", 8),
        fg=muted,
        bg=card,
        justify="left",
    ).pack(anchor="w", pady=(2, 12))

    def _field(label: str, show: str = "") -> tk.Entry:
        tk.Label(box, text=label, font=("Segoe UI", 8), fg=cream, bg=card).pack(anchor="w")
        ent = tk.Entry(box, bg=field, fg=cream, insertbackground=accent, relief="flat", font=("Segoe UI", 10), show=show)
        ent.pack(fill="x", ipady=4, pady=(2, 8))
        return ent

    ent_email = _field("E-mail")
    ent_pass = _field("Senha", show="•")
    if config.get("nexnote_email"):
        ent_email.insert(0, config["nexnote_email"])

    lbl_err = tk.Label(box, text="", font=("Segoe UI", 8), fg=palette.DANGER, bg=card, anchor="w", justify="left")
    lbl_err.pack(fill="x")

    btn = tk.Button(
        box,
        text="Entrar",
        font=("Segoe UI Semibold", 9),
        bg=accent,
        fg="#FFFFFF",
        activebackground=palette.ACCENT_HOVER,
        bd=0,
        pady=6,
        cursor="hand2",
    )
    btn.pack(fill="x", pady=(6, 0))

    def _submit(event=None):
        email = ent_email.get().strip()
        password = ent_pass.get()
        if not email or not password:
            lbl_err.configure(text="Preencha e-mail e senha.")
            return
        btn.configure(text="Entrando...", state="disabled")
        lbl_err.configure(text="")

        def _bg():
            try:
                nexnote_bridge.login(email, password, config)
                err = ""
            except Exception as e:  # mensagem do servidor ou de rede
                err = str(e) or "Não foi possível entrar."

            def _done():
                if not win.winfo_exists():
                    return
                if err:
                    btn.configure(text="Entrar", state="normal")
                    lbl_err.configure(text=err)
                    return
                win.destroy()
                on_success()

            root.after(0, _done)

        threading.Thread(target=_bg, daemon=True).start()

    btn.configure(command=_submit)
    win.bind("<Return>", _submit)
    win.bind("<Escape>", lambda e: win.destroy())
    (ent_pass if ent_email.get() else ent_email).focus_set()
    win.grab_set()
