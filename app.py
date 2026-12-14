"""Скрытый Chrome (chrome-screen-mirror) + удобный пульт в видимом браузере.

Запуск:  python app.py [адрес]
Выход:   Ctrl+C в консоли или кнопка «Выключить» в интерфейсе.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import secrets
import sys
import time
import webbrowser
from pathlib import Path

import uvicorn
from fastapi import Body, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse

import screen_mirror.display
import screen_mirror.uc_chrome as uc_chrome
from screen_mirror import MirrorConfig, map_click, start_session, stop_session
from store import FIELDS, Store

BASE = Path(__file__).resolve().parent
SESSION_ID = "main"
TOKEN = secrets.token_urlsafe(24)  # чтобы чужие сайты не могли управлять браузером
MODIFIERS = {"Control", "Shift", "Alt", "Meta", "AltGraph", "CapsLock"}

log = logging.getLogger("mirror")


# --- доработки chrome-screen-mirror 0.1.0 ------------------------------------

def patch_library() -> None:
    original_kwargs = uc_chrome.sb_kwargs

    def sb_kwargs(**kw):
        result = original_kwargs(**kw)
        # Фоновое окно не должно «засыпать», иначе картинка замирает.
        result["chromium_arg"] += (
            ",--disable-backgrounding-occluded-windows"
            ",--disable-renderer-backgrounding"
            ",--disable-background-timer-throttling"
        )
        if os.name == "nt":
            result["window_position"] = "-32000,-32000"
        # Библиотека всегда отключает песочницу Chrome; вне Linux это лишнее.
        if os.name == "nt" or sys.platform == "darwin":
            result["chromium_arg"] = result["chromium_arg"].replace(",--no-sandbox", "")
        if os.environ.get("CHROME_PATH"):
            result["binary_location"] = os.environ["CHROME_PATH"]
        return result

    uc_chrome.sb_kwargs = sb_kwargs

    # Оригинал ждёт 40 секунд на коротких страницах (меньше 2000 символов).
    def page_ready(sb) -> bool:
        try:
            return sb.execute_script("return document.readyState") != "loading"
        except Exception:
            return False

    uc_chrome._page_has_content = page_ready

    if sys.platform == "darwin":  # на macOS нет Xvfb
        screen_mirror.display.ensure_xvfb = lambda: ""


async def hide_window(session) -> None:
    """Windows/macOS: убрать окно с экрана (на Linux оно и так на виртуальном дисплее)."""
    if os.name != "nt" and sys.platform != "darwin":
        return
    try:
        cdp = await session.page.context.new_cdp_session(session.page)
        win = await cdp.send("Browser.getWindowForTarget")
        await cdp.send("Browser.setWindowBounds", {
            "windowId": win["windowId"],
            "bounds": {"left": -32000, "top": -32000},
        })
        if os.name == "nt":
            browser_cdp = await session._browser.new_browser_cdp_session()
            info = await browser_cdp.send("SystemInfo.getProcessInfo")
            pid = next(p["id"] for p in info["processInfo"] if p["type"] == "browser")
            remove_from_taskbar(pid)
    except Exception:
        log.warning("Не удалось спрятать окно Chrome", exc_info=True)


def remove_from_taskbar(pid: int) -> None:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    GWL_EXSTYLE, TOOLWINDOW, APPWINDOW = -20, 0x80, 0x40000
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.ShowWindow(hwnd, 0)  # SW_HIDE, чтобы панель задач заметила стиль
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, (style | TOOLWINDOW) & ~APPWINDOW)
            user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
        return True

    user32.EnumWindows(enum_proc(callback), 0)


# --- мост между интерфейсом и скрытым браузером -------------------------------

class Mirror:
    def __init__(self, cfg: MirrorConfig) -> None:
        self.cfg = cfg
        self.session = None
        self.clients: set[WebSocket] = set()
        self.frame: str | None = None
        self.status = "Запускаю скрытый Chrome…"
        self.tasks: set[asyncio.Task] = set()

    def spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def broadcast(self, msg: dict) -> None:
        for ws in list(self.clients):
            try:
                await ws.send_json(msg)
            except Exception:
                self.clients.discard(ws)

    async def set_status(self, text: str) -> None:
        self.status = text
        await self.broadcast({"t": "status", "message": text})

    async def start(self) -> None:
        try:
            session = await start_session(self.cfg)
            if session.page is None:
                raise RuntimeError("не удалось подключиться к Chrome по CDP (см. консоль)")
            await hide_window(session)
            context = session.page.context
            context.on("page", lambda page: self.spawn(self.use_page(page)))
            for page in context.pages:
                self.watch(page)
            self.session = session
            await self.set_status("")
            await self.snapshot()
            await self.pump()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("Ошибка скрытого браузера")
            await self.set_status(f"Ошибка: {exc}")

    def watch(self, page) -> None:
        page.on("close", lambda *_: self.spawn(self.page_closed(page)))

    async def use_page(self, page, new: bool = True) -> None:
        """Переключить трансляцию на другую вкладку."""
        if new:
            self.watch(page)
        session = self.session
        if session._cdp is not None:
            with contextlib.suppress(Exception):
                await session._cdp.send("Page.stopScreencast")
            session._cdp = None
        session.page = page
        with contextlib.suppress(Exception):
            await page.bring_to_front()
            await page.set_viewport_size({"width": session.width, "height": session.height})
        await session.start_screencast()
        await self.snapshot()

    async def page_closed(self, page) -> None:
        session = self.session
        if session is None or session.page is not page or session.stop.is_set():
            return
        context = page.context
        rest = [p for p in context.pages if not p.is_closed()]
        if rest:
            await self.use_page(rest[-1], new=False)
        else:
            await self.use_page(await context.new_page(), new=False)

    async def snapshot(self) -> None:
        """Screencast шлёт кадры только при изменениях, поэтому первый берём сами."""
        try:
            jpeg = await self.session.page.screenshot(type="jpeg", quality=80)
        except Exception:
            return
        import base64

        self.frame = base64.b64encode(jpeg).decode("ascii")
        await self.broadcast({"t": "frame", "b64": self.frame})

    async def pump(self) -> None:
        last_info = None
        while not self.session.stop.is_set():
            try:
                queue = self.session._frames
                self.frame, _ = await asyncio.wait_for(queue.get(), timeout=0.5)
                await self.broadcast({"t": "frame", "b64": self.frame})
            except asyncio.TimeoutError:
                pass
            info = await self.page_info()
            if info != last_info:
                last_info = info
                await self.broadcast(info)

    async def page_info(self) -> dict:
        page = self.session.page
        title = ""
        with contextlib.suppress(Exception):
            title = await asyncio.wait_for(page.title(), timeout=0.5)
        return {"t": "page", "url": page.url, "title": title}

    async def handle(self, ws: WebSocket, msg: dict) -> None:
        if self.session is None:
            return
        session, page = self.session, self.session.page
        kind = msg.get("t")

        if kind in ("move", "down", "up", "wheel"):
            x, y = map_click(msg["x"], msg["y"], session.width, session.height)
            await page.mouse.move(x, y)
            if kind == "wheel":
                await page.mouse.wheel(float(msg["dx"]), float(msg["dy"]))
            elif kind in ("down", "up"):
                button = msg.get("button", "left")
                count = max(1, min(int(msg.get("count", 1)), 3))
                action = page.mouse.down if kind == "down" else page.mouse.up
                await action(button=button, click_count=count)
        elif kind == "key":
            await self.press(page, msg)
        elif kind == "type":
            await page.keyboard.insert_text(str(msg.get("text", "")))
        elif kind == "copy":
            text = await page.evaluate(
                """() => {
                    const el = document.activeElement;
                    if (el && typeof el.selectionStart === 'number')
                        return el.value.slice(el.selectionStart, el.selectionEnd);
                    return String(window.getSelection());
                }"""
            )
            await ws.send_json({"t": "clipboard", "text": text})
            if msg.get("cut") and text:
                await page.keyboard.press("Delete")
        elif kind == "navigate":
            self.spawn(self.navigate(page.goto(msg["url"], wait_until="domcontentloaded")))
        elif kind == "back":
            self.spawn(self.navigate(page.go_back(wait_until="domcontentloaded")))
        elif kind == "forward":
            self.spawn(self.navigate(page.go_forward(wait_until="domcontentloaded")))
        elif kind == "reload":
            self.spawn(self.navigate(page.reload(wait_until="domcontentloaded")))

    async def press(self, page, msg: dict) -> None:
        key, code = str(msg.get("key", "")), str(msg.get("code", ""))
        if not key or key in MODIFIERS or key in ("Dead", "Process", "Unidentified"):
            return
        mods = [name for flag, name in (("ctrl", "Control"), ("alt", "Alt"), ("meta", "Meta"))
                if msg.get(flag)]
        if len(key) == 1 and not mods:
            await page.keyboard.type(key)
            return
        # Горячие клавиши работают и при русской раскладке.
        if mods and code.startswith("Key"):
            key = code[3:].lower()
        if msg.get("shift"):
            mods.append("Shift")
        await page.keyboard.press("+".join(mods + [key]))

    async def save_snapshot(self) -> str:
        """Сохранить HTML и картинку текущей страницы — для настройки автооформления."""
        if self.session is None:
            raise ValueError("Скрытый браузер ещё не запущен")
        page = self.session.page
        folder = BASE / "snapshots"
        folder.mkdir(exist_ok=True)
        name = time.strftime("%Y-%m-%d_%H-%M-%S")
        (folder / f"{name}.html").write_text(await page.content(), encoding="utf-8")
        await page.screenshot(path=str(folder / f"{name}.png"))
        return str(folder / f"{name}.html")

    async def navigate(self, action) -> None:
        try:
            await action
        except Exception as exc:
            await self.broadcast({"t": "notice", "message": str(exc).splitlines()[0]})
        await self.snapshot()


def build_app(mirror: Mirror, store: Store, ui_url: str, open_ui: bool, shutdown) -> FastAPI:
    async def boot() -> None:
        if open_ui:
            # Открываем ДО запуска Chrome: позже на Linux DISPLAY указывает на Xvfb.
            await asyncio.sleep(1)
            webbrowser.open(ui_url)
        await mirror.start()

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        mirror.spawn(boot())
        yield
        for task in list(mirror.tasks):
            task.cancel()
        await stop_session(SESSION_ID, flush=False)

    app = FastAPI(lifespan=lifespan)

    def check(token: str) -> None:
        if not secrets.compare_digest(token.encode(), TOKEN.encode()):
            raise HTTPException(403, "Неверный ключ: откройте ссылку из консоли")

    @app.get("/")
    async def index(token: str = ""):
        check(token)
        return HTMLResponse((BASE / "index.html").read_text(encoding="utf-8"))

    @app.get("/viewer.js")
    async def script():
        return FileResponse(BASE / "viewer.js", media_type="text/javascript")

    @app.get("/panel.js")
    async def panel_script():
        return FileResponse(BASE / "panel.js", media_type="text/javascript")

    async def change(action, *args) -> dict:
        """Изменить данные и сообщить всем открытым вкладкам пульта."""
        try:
            action(*args)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        await mirror.broadcast({"t": "data"})
        return store.data

    def check_kind(kind: str) -> None:
        if kind not in FIELDS:
            raise HTTPException(404, "Нет такого раздела")

    @app.get("/api/data")
    async def get_data(x_token: str = Header("")):
        check(x_token)
        return store.data

    @app.post("/api/order")
    async def order(ids: list[str] = Body(...), x_token: str = Header("")):
        check(x_token)
        return await change(store.reorder, ids)

    @app.post("/api/snapshot")
    async def snapshot(x_token: str = Header("")):
        check(x_token)
        try:
            return {"path": await mirror.save_snapshot()}
        except Exception as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/{kind}")
    async def save(kind: str, item: dict = Body(...), x_token: str = Header("")):
        check(x_token)
        check_kind(kind)
        return await change(store.save, kind, item)

    @app.delete("/api/{kind}/{item_id}")
    async def delete(kind: str, item_id: str, x_token: str = Header("")):
        check(x_token)
        check_kind(kind)
        return await change(store.delete, kind, item_id)

    @app.websocket("/ws")
    async def socket(ws: WebSocket, token: str = ""):
        if not secrets.compare_digest(token.encode(), TOKEN.encode()):
            await ws.close(code=1008)
            return
        await ws.accept()
        mirror.clients.add(ws)
        try:
            await ws.send_json({"t": "status", "message": mirror.status})
            if mirror.frame:
                await ws.send_json({"t": "frame", "b64": mirror.frame})
            if mirror.session:
                await ws.send_json(await mirror.page_info())
            while True:
                try:
                    msg = json.loads(await ws.receive_text())
                    if msg.get("t") == "shutdown":
                        await mirror.broadcast({"t": "bye"})
                        shutdown()
                        break
                    await mirror.handle(ws, msg)
                except WebSocketDisconnect:
                    raise
                except Exception:
                    log.warning("Событие не обработано", exc_info=True)
        except WebSocketDisconnect:
            pass
        finally:
            mirror.clients.discard(ws)

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Пульт для скрытого Chrome")
    parser.add_argument("url", nargs="?", default="https://www.google.com")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--profile", default=str(BASE / "chrome-profile"))
    parser.add_argument("--data", default=str(BASE / "data.json"), help="файл справочников")
    parser.add_argument("--no-open", action="store_true", help="не открывать интерфейс")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    patch_library()

    ui_url = f"http://127.0.0.1:{args.port}/?token={TOKEN}"
    mirror = Mirror(MirrorConfig(
        session_id=SESSION_ID, start_url=args.url, profile_path=args.profile,
    ))
    server: uvicorn.Server | None = None

    def shutdown() -> None:
        server.should_exit = True

    app = build_app(mirror, Store(Path(args.data)), ui_url, not args.no_open, shutdown)
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=args.port, log_level="warning",
        timeout_graceful_shutdown=3,
    ))
    print(f"\nИнтерфейс: {ui_url}\n", flush=True)
    server.run()


if __name__ == "__main__":
    main()
