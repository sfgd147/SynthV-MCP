"""Windows companion for a fixed set of Synthesizer V commands, without clipboard access."""

import ctypes
import json
import subprocess
import time
import uuid
from contextvars import ContextVar
from ctypes import wintypes
from pathlib import Path

import win32api
import win32con as C
import win32gui as G
import win32process

from bridge import CHANNEL, BridgeError, Route, checkpoint
from settings import APP, PANEL_TITLE, VERSION, find_executable
from svp_files import _banks, _check, _leaf, _load, _path, effective_database

EXPORT = ("导出为文件", "Export to Files", "Export to File", "Bounce to Files")
SELECTED = ContextVar("selected_synthv_pid", default=None)
EXE = ContextVar("selected_synthv_exe")


def process_path(pid):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    query = kernel.QueryFullProcessImageNameW
    query.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    handle = win32api.OpenProcess(0x1000, False, pid)
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if query(int(handle), 0, buf, ctypes.byref(size)):
            return Path(buf.value)
    finally:
        handle.Close()


def windows():
    handles = []
    try:
        G.EnumWindows(lambda h, _: handles.append(h) if G.IsWindowVisible(h) else None, None)
    except Exception as exc:
        raise BridgeError(
            "DESKTOP_UNAVAILABLE",
            "Cannot enumerate windows. Run the MCP client on "
            "the same interactive desktop and privilege level as SynthV.",
        ) from exc
    return handles


def pid_of(h):
    return win32process.GetWindowThreadProcessId(h)[1]


def matching_windows():
    matches = []
    for hwnd in windows():
        try:
            if G.GetWindowText(hwnd).startswith(APP) and process_path(pid_of(hwnd)) == EXE.get():
                matches.append(hwnd)
        except Exception as exc:
            if G.IsWindow(hwnd):
                raise BridgeError(
                    "WINDOW_ACCESS", "Cannot verify SynthV process identity. Check privileges."
                ) from exc
    return matches


def studio(optional=False):
    matches = matching_windows()
    pid = SELECTED.get()
    if pid is not None:
        matches = [h for h in matches if pid_of(h) == pid]
        if not matches and not optional:
            raise BridgeError("PID_GONE", "Selected SynthV process is gone. Call studio_status.", pid=pid)
    if not matches:
        if optional:
            return None
        raise BridgeError("EDITOR_OFFLINE", "No SynthV window. Use open_project on a saved file.")
    if len(matches) != 1:
        raise BridgeError(
            "AMBIGUOUS_EDITOR",
            "Choose a PID from studio_status before continuing.",
            instances=[window_info(h) for h in matches],
        )
    SELECTED.set(pid_of(matches[0]))
    return matches[0]


def select_pid(allow_absent=False):
    hwnd = studio(optional=allow_absent)
    return pid_of(hwnd) if hwnd else None


def wait_for(fn, seconds, msg):
    end = time.monotonic() + seconds
    while True:
        checkpoint()
        result = fn()
        if result:
            return result
        if time.monotonic() >= end:
            raise TimeoutError(msg)
        time.sleep(0.12)


def dirty(h):
    return "*" in G.GetWindowText(h)


def verify(h, path=None):
    _check(studio() == h and G.IsWindowEnabled(h), "Window changed or modal dialog is open")
    if path:
        title = G.GetWindowText(h).replace("*", "").strip()
        _check(title == APP + " - " + path.name, "Unexpected project title: " + title)


def uia():
    # Initialize COM for each worker thread. comtypes unwinds main-thread COM on exit.
    import comtypes
    import comtypes.client

    u = comtypes.client.GetModule("UIAutomationCore.dll")
    return comtypes.client.CreateObject(u.CUIAutomation, interface=u.IUIAutomation)


class Panel:
    def __init__(self, h):
        self.h = h
        self.a = uia()
        self.refresh()

    def refresh(self):
        root = self.a.ElementFromHandle(self.h)
        items = root.FindAll(4, self.a.CreatePropertyCondition(30003, 50000))
        self.buttons = []
        for i in range(items.Length):
            b = items.GetElement(i)
            self.buttons.append((b.CurrentName, b.CurrentHelpText or "", b))

    def button(self, names, help_text=()):
        hits = [
            b
            for name, desc, b in self.buttons
            if name in names or any(part.lower() in desc.lower() for part in help_text)
        ]
        _check(len(hits) < 2, "Ambiguous control in SynthV")
        return hits[0] if hits else None

    def press(self, b, target=None, *, invoke=False):
        target = target or self.h
        if target == self.h:
            verify(self.h)
        _check(
            b is not None and b.CurrentIsEnabled and b.CurrentProcessId == pid_of(self.h) == pid_of(target),
            "Missing or disabled SynthV control",
        )
        if invoke:
            # Some JUCE versions expose a native Invoke pattern. This also works
            # while the editor is occluded and does not send mouse events.
            try:
                import comtypes.client

                u = comtypes.client.GetModule("UIAutomationCore.dll")
                action = b.GetCurrentPattern(10000).QueryInterface(u.IUIAutomationInvokePattern)
            except Exception:
                action = None
            if action is not None:
                checkpoint(writing=True)
                action.Invoke()
                time.sleep(0.35)
                return
        r = b.CurrentBoundingRectangle
        _check(r.right > r.left and r.bottom > r.top, "Control not visible")
        xy = ((r.left + r.right) // 2, (r.top + r.bottom) // 2)
        x, y = G.ScreenToClient(target, xy)
        _, _, w, height = G.GetClientRect(target)
        _check(0 <= x < w and 0 <= y < height, "Control is outside SynthV client area")
        checkpoint(writing=True)
        lp = win32api.MAKELONG(x, y)
        for msg, flag in [(C.WM_MOUSEMOVE, 0), (C.WM_LBUTTONDOWN, C.MK_LBUTTON), (C.WM_LBUTTONUP, 0)]:
            G.PostMessage(target, msg, flag, lp)
            time.sleep(0.045)
        time.sleep(0.28)

    def show(self, names, help_text):
        if self.button(names) is None:
            self.press(self.button((), help_text))
            self.refresh()

    def endpoint(self):
        # JUCE may completely remove disabled controls from the UIA tree.
        hits = []
        for name, _, button in self.buttons:
            prefix, _, channel = (name or "").partition(" #")
            if prefix in ("Connect", "Disconnect") and CHANNEL.fullmatch(channel) and button.CurrentIsEnabled:
                hits.append((channel, button))
        if len(hits) > 1:
            raise BridgeError("AMBIGUOUS_PANEL", "More than one v4 panel. Check installed scripts.")
        return hits[0] if hits else (None, None)

    def connected(self):
        _, button = self.endpoint()
        return bool(button.CurrentName.startswith("Disconnect #")) if button is not None else None

    def connect(self):
        def loaded():
            self.refresh()
            return (
                self.endpoint()[0]
                or self.button((PANEL_TITLE,))
                or self.button((), ("脚本文件夹", "scripts folder", "script folder"))
            )

        wait_for(loaded, 8, "Editor not ready. Show the Scripts panel and use connect_editor.")
        if self.endpoint()[0] is None:
            if self.button((PANEL_TITLE,)) is None:
                script_button = self.button((), ("脚本文件夹", "scripts folder", "script folder"))
                if script_button is not None:
                    self.press(script_button, invoke=True)

                    def scripts_ready():
                        self.refresh()
                        return self.endpoint()[0] or self.button((PANEL_TITLE,))

                    wait_for(
                        scripts_ready,
                        4,
                        "Panel missing. Run bootstrap.py doctor, restart SynthV and show Scripts.",
                    )
            if self.endpoint()[0] is None:
                title = self.button((PANEL_TITLE,))
                if title is None:
                    raise BridgeError(
                        "PANEL_MISSING", "Run bootstrap.py doctor. Restart SynthV and show Scripts."
                    )
                self.press(title, invoke=True)
                self.refresh()

        def start():
            self.refresh()
            channel, button = self.endpoint()
            return (channel, button) if channel else None

        channel, button = wait_for(start, 3, "Cannot find Connect # on the SynthV MCP 4 panel.")
        if not self.connected():
            self.press(button, invoke=True)

        def confirmed():
            self.refresh()
            return self.endpoint()[0] == channel and self.connected()

        wait_for(
            confirmed,
            4,
            "Connection not confirmed. Check the panel message, bring this PID "
            "to the foreground and run connect_editor. No project edits were sent.",
        )
        return channel

    def render_fields(self):
        import comtypes.client

        u = comtypes.client.GetModule("UIAutomationCore.dll")
        root = self.a.ElementFromHandle(self.h)
        edits = root.FindAll(4, self.a.CreatePropertyCondition(30003, 50004))
        values = []
        for i in range(edits.Length):
            edit = edits.GetElement(i)
            if edit.CurrentName:
                continue
            value = edit.GetCurrentPropertyValue(30045)
            if not isinstance(value, str) or not value:
                try:
                    pattern = edit.GetCurrentPattern(10014).QueryInterface(u.IUIAutomationTextPattern)
                    value = pattern.DocumentRange.GetText(1024)
                except Exception:
                    continue
            if value:
                values.append(value)
        return values


def window_info(h):
    return dict(
        pid=pid_of(h),
        title=G.GetWindowText(h),
        dirty=dirty(h),
        enabled=bool(G.IsWindowEnabled(h)),
        minimized=bool(G.IsIconic(h)),
    )


def describe():
    matches = matching_windows()
    all_windows = [window_info(h) for h in matches]
    out = dict(
        ok=True,
        running=bool(matches),
        instances=all_windows,
        requires_pid=len(matches) > 1,
        executable=str(EXE.get()),
        can_launch_from_server=launch_is_safe(),
    )
    if SELECTED.get() is None and len(matches) != 1:
        return out
    h = studio()
    out.update(window_info(h))
    if out["enabled"] and not out["minimized"]:
        panel = Panel(h)
        out.update(
            scripts_visible=panel.button((PANEL_TITLE,)) is not None,
            render_visible=panel.button(EXPORT) is not None,
            panel_connected=panel.connected(),
        )
        if out["render_visible"]:
            out["render_fields"] = panel.render_fields()[:2]
    return out


def identity(h):
    pid = pid_of(h)
    with_handle = win32api.OpenProcess(0x1000, False, pid)
    try:
        born = win32process.GetProcessTimes(with_handle)["CreationTime"].isoformat()
    finally:
        with_handle.Close()
    return dict(pid=pid, window=h, created=born, version=VERSION)


def remember(h, channel, runtime):
    verify(h)
    marker = identity(h)
    route = Route(marker["pid"], channel)
    runtime.mkdir(parents=True, exist_ok=True)
    tmp = runtime / (uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_text(json.dumps(dict(marker, channel=channel)), encoding="utf-8")
        tmp.replace(runtime / f"instance-{route.pid}.json")
    finally:
        tmp.unlink(missing_ok=True)
    return route


def resolve_route(runtime):
    h = studio()
    verify(h)
    marker = identity(h)
    try:
        cache = json.loads((runtime / f"instance-{pid_of(h)}.json").read_bytes())
        if isinstance(cache, dict):
            channel = cache.pop("channel", None)
            if cache == marker and isinstance(channel, str) and CHANNEL.fullmatch(channel):
                return Route(pid_of(h), channel)
    except (ValueError, OSError, UnicodeError):
        pass
    panel = Panel(h)
    channel, _ = panel.endpoint()
    if not channel or not panel.connected():
        raise BridgeError(
            "PANEL_OFFLINE", "Use connect_editor with this PID to connect SynthV MCP 4.", pid=pid_of(h)
        )
    return remember(h, channel, runtime)


def focus(h):
    if G.IsIconic(h):
        G.ShowWindow(h, C.SW_RESTORE)
    if G.GetForegroundWindow() != h:
        try:
            G.SetForegroundWindow(h)
        except Exception:
            pass
    wait_for(lambda: G.GetForegroundWindow() == h, 1.5, "Bring Synthesizer V to the foreground first")


def menu_action(h, command, path=None):
    _check(command in ("O", "S"), "Unsupported file command")
    focus(h)
    verify(h, path)
    _check(
        not any(
            win32api.GetAsyncKeyState(k) & 0x8000
            for k in (C.VK_CONTROL, C.VK_MENU, C.VK_SHIFT, C.VK_LWIN, C.VK_RWIN)
        ),
        "Release modifier keys",
    )
    _check(G.GetForegroundWindow() == h, "Window focus changed")
    panel = Panel(h)

    def items(win):
        root = panel.a.ElementFromHandle(win)
        children = root.FindAll(4, panel.a.CreatePropertyCondition(30003, 50011))
        return [children.GetElement(i) for i in range(children.Length)]

    file = [x for x in items(h) if x.CurrentName in ("文件", "File")]
    _check(len(file) == 1, "File menu unavailable")
    before = set(windows())
    panel.press(file[0])
    popups = [w for w in windows() if w not in before and pid_of(w) == pid_of(h)]
    names = ("打开", "Open") if command == "O" else ("保存", "Save")
    matches = []
    report = []
    for w in popups + [h]:
        entries = items(w)
        report.append((G.GetClassName(w), [x.CurrentName for x in entries][:10]))
        for x in entries:
            if x.CurrentName.split("\t")[0].strip().rstrip(".…") in names:
                matches.append((x, w))
    _check(len(matches) == 1, "Could not uniquely match File menu action: " + str(report))
    panel.press(*matches[0])


def open_dialog(h, path):
    pid = pid_of(h)

    def find_dialog():
        matches = [
            w
            for w in windows()
            if pid_of(w) == pid
            and G.GetClassName(w) == "#32770"
            and G.GetWindowText(w).lower().startswith(("打开", "open", "选择工程", "选择项目"))
        ]
        return matches[0] if len(matches) == 1 else None

    dialog = wait_for(find_dialog, 5, "No SynthV Open dialog detected. Check for pending prompts.")

    def filename_field():
        edits = []

        def visit(child, _):
            if G.GetClassName(child) == "Edit" and G.IsWindowVisible(child):
                parent = G.GetParent(child)
                if 1148 in (
                    G.GetDlgCtrlID(parent),
                    G.GetDlgCtrlID(G.GetParent(parent)),
                    G.GetDlgCtrlID(child),
                ):
                    edits.append(child)

        G.EnumChildWindows(dialog, visit, None)
        return edits[0] if len(edits) == 1 else None

    edit = wait_for(filename_field, 3, "Cannot identify the SynthV Open dialog filename field")
    ok = G.GetDlgItem(dialog, C.IDOK)
    _check(ok and find_dialog() == dialog and not dirty(h) and pid_of(edit) == pid, "File dialog changed")
    _check(G.SendMessage(edit, C.WM_SETTEXT, 0, str(path)), "Could not enter filename")
    checkpoint(writing=True)
    G.PostMessage(ok, C.BM_CLICK, 0, 0)


def launch_is_safe(*, standalone_cli=False):
    # A Windows stdio client can own a kill-on-close Job. An editor launched into
    # that Job would be terminated with unsaved work when the client disconnects.
    import win32job as jobs

    try:
        if not jobs.IsProcessInJob(win32api.GetCurrentProcess(), None):
            return True
        # A process can be in nested jobs. QueryInformationJobObject(None)
        # cannot certify every ancestor. A managed stdio host must delegate.
        if not standalone_cli:
            return False
        info = jobs.QueryInformationJobObject(None, jobs.JobObjectExtendedLimitInformation)
        flags = info["BasicLimitInformation"]["LimitFlags"]
        return not (flags & jobs.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE) or bool(
            flags & jobs.JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK
        )
    except Exception:
        return False


def modal_title(h):
    # SynthV's internal JUCE dialogs can leave the native parent enabled.
    panel = Panel(h)
    root = panel.a.ElementFromHandle(h)
    children = root.FindAll(4, panel.a.CreatePropertyCondition(30003, 50032))
    for i in range(children.Length):
        child = children.GetElement(i)
        if child.CurrentName and not child.CurrentIsOffscreen:
            return child.CurrentName[:120]
    return None


def wait_opened(path, child=None):
    title = APP + " - " + path.name
    started = time.monotonic()
    last_probe = started

    def opened():
        nonlocal last_probe
        if child is not None and child.poll() is not None:
            raise BridgeError(
                "LAUNCH_EXITED", "Launched process exited. No other window was used.", pid=child.pid
            )
        win = studio(True)
        if win and G.IsWindowEnabled(win) and G.GetWindowText(win).replace("*", "").strip() == title:
            return win
        now = time.monotonic()
        if win and now - started >= 4 and now - last_probe > 1.5:
            last_probe = now
            label = modal_title(win)
            if label or not G.IsWindowEnabled(win):
                raise BridgeError(
                    "EDITOR_DIALOG",
                    "A SynthV prompt needs attention. No dialog accepted.",
                    dialog=label,
                    pid=pid_of(win),
                    uncertain=True,
                )

    try:
        h = wait_for(opened, 45, "Open did not complete. Inspect the editor for dialogs. No prompt accepted.")
    except TimeoutError as exc:
        raise BridgeError("OPEN_PENDING", str(exc), pid=SELECTED.get(), uncertain=True) from exc
    time.sleep(0.45)
    verify(h, path)
    return h


def launch_project(path, *, standalone_cli=False):
    _load(path)
    if not launch_is_safe(standalone_cli=standalone_cli):
        raise BridgeError(
            "LAUNCH_FROM_CLIENT",
            "This host may terminate child apps on disconnect. "
            "Open the file in SynthV first or run client.py open_project from your desktop.",
        )
    exe = EXE.get()
    checkpoint(writing=True)
    child = subprocess.Popen(
        [str(exe), str(path)],
        cwd=exe.parent,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    SELECTED.set(child.pid)
    return wait_opened(path, child)


def launch_for_client(raw, new_instance):
    # The bundled CLI can own the GUI directly if its job allows independent apps.
    path = _path(raw, ".svp")
    if not new_instance and studio(True):
        raise BridgeError("WINDOW_CHANGED", "A window appeared. Check studio_status and use an explicit pid.")
    return pid_of(launch_project(path, standalone_cli=True))


def open_and_connect(path, runtime, new_instance=False):
    h = None if new_instance else studio(optional=SELECTED.get() is None)
    if path is not None:
        _load(path)
        title = APP + " - " + path.name
        if not h:
            h = launch_project(path)
        elif G.GetWindowText(h).replace("*", "").strip() != title:
            _check(not dirty(h), "Save the current project first. Unsaved changes will not be discarded.")
            menu_action(h, "O")
            open_dialog(h, path)
            h = wait_opened(path)
    _check(h, "Open a saved project or use open_project first")
    verify(h, path)
    _check(".svp" in G.GetWindowText(h).lower(), "Connect requires a saved .svp")
    if G.IsIconic(h):
        G.ShowWindow(h, C.SW_RESTORE)
    try:
        panel = Panel(h)
        channel = panel.connect()
        return remember(h, channel, runtime)
    except BridgeError as exc:
        exc.reply["pid"] = pid_of(h)
        raise
    except (TimeoutError, ValueError) as exc:
        raise BridgeError("CONNECT_PENDING", str(exc), pid=pid_of(h), uncertain=True) from exc


def current_voice(path, args, state):
    ref = state.get("active_group")
    _check(ref, "No active vocal group. Select a vocal group in SynthV or use switch_voice on a file.")
    for key in ("uuid", "group", "track"):
        if "version" in args or key in args:
            _check(args.get(key) == ref[key], "Use the current active_group from status. Mismatched " + key)
    h = studio()
    verify(h, path)
    focus(h)
    panel = Panel(h)
    panel.show(
        ("Voice Part", "声部"), ("为当前音符组设置歌声", "voice for the current", "voice of the current")
    )

    def elements(hwnd, kind):
        root = panel.a.ElementFromHandle(hwnd)
        children = root.FindAll(4, panel.a.CreatePropertyCondition(30003, kind))
        return [children.GetElement(i) for i in range(children.Length)]

    def revision():
        _check(panel.button(("Voice Part", "声部")) is not None, "Voice panel not identified")
        combos = [(b, str(b.GetCurrentPropertyValue(30045)).strip()) for b in elements(h, 50003)]
        hits = [(b, v) for b, v in combos if v.isdecimal() and len(v) <= 6]
        _check(
            len(hits) == 1,
            "Expected exactly one numeric version dropdown. Observed " + str([v for _, v in combos]),
        )
        return hits[0]

    combo, old = revision()
    obj, _ = _load(path)
    _check(ref["track"] <= len(obj["tracks"]), "Save new tracks before selecting a voice")
    track = obj["tracks"][ref["track"] - 1]
    refs = [track["mainRef"], *track["groups"]]
    _check(
        ref["group"] <= len(refs) and refs[ref["group"] - 1]["groupID"] == ref["uuid"],
        "Save changes to group structure before selecting a voice",
    )
    stored = refs[ref["group"] - 1]
    db = effective_database(track["mainRef"]["database"], stored.get("database", {}))
    result = dict(
        ok=True,
        active_group=ref,
        saved_singer=db.get("name"),
        saved_version=db.get("version"),
        version=old,
        changed=False,
    )
    new = args.get("version")
    if new is None:
        return result
    _check(old == args.get("expected_version"), "Voice version changed. Read active_voice before editing.")
    if new == old:
        return result
    _check(
        stored
        and db.get("name")
        and any(b["singer"] == db["name"] and new in b["versions"] for b in _banks()),
        "No matching installed version for this saved singer. Save the track once or use switch_voice.",
    )
    _check(state["playback"]["status"] == "stopped", "Stop playback before changing voice")
    before = set(windows())
    verify(h, path)
    panel.press(combo)
    popups = [w for w in windows() if w not in before and pid_of(w) == pid_of(h)]
    picks = [(b, w) for w in popups for b in elements(w, 50011) if b.CurrentName.strip() == new]
    _check(
        len(picks) == 1,
        "Voice version not uniquely selectable in the SynthV dropdown. Close the menu and check version.",
    )
    panel.press(*picks[0])
    time.sleep(0.45)
    verify(h, path)
    panel.refresh()
    _, after = revision()
    _check(after == new, "Version switch not confirmed. Check the voice panel before retrying.")
    return dict(result, previous_version=old, version=after, changed=True, dirty=dirty(h))


def selected_changed(state, obj):
    live, saved = state["tracks"], obj["tracks"]
    return len(live) != len(saved) or any(
        t["bounced"] != bool(s.get("renderEnabled")) for t, s in zip(live, saved, strict=True)
    )


def save(path, args, backup_dir, state):
    h = studio()
    verify(h, path)
    obj, digest = _load(path)
    if "sha256" in args:
        _check(digest == args["sha256"].lower(), "The on-disk project has changed")
    if not dirty(h) and not selected_changed(state, obj):
        return dict(ok=True, saved=False, reason="already clean", path=str(path), sha256=digest)
    backup_dir.mkdir(exist_ok=True, parents=True)
    backup = backup_dir / (digest + ".svp")
    if not backup.exists():
        with backup.open("xb") as stream:
            stream.write(path.read_bytes())
    _check(_load(backup)[1] == digest and _load(path)[1] == digest, "Disk changed during backup")
    stamp = path.stat().st_mtime_ns
    menu_action(h, "S", path)

    def complete():
        if not dirty(h) and path.is_file() and path.stat().st_mtime_ns != stamp:
            try:
                return _load(path)[1]
            except (ValueError, OSError):
                return None

    after = wait_for(complete, 8, "Save not confirmed. Inspect SynthV and the on-disk file before retrying.")
    verify(h, path)
    _check(
        not selected_changed(state, _load(path)[0]),
        "The editor did not retain the stem selection. Inspect the saved project.",
    )
    return dict(ok=True, saved=True, path=str(path), sha256=after, backup=str(backup))


def render(path, timeout, state):
    from audio_check import inspect_wav

    h = studio()
    verify(h, path)
    _check(not dirty(h), "Save project before rendering")
    obj, before = _load(path)
    _check(not selected_changed(state, obj), "Save the updated stem selection before rendering")
    config = obj["renderConfig"]
    dest, name = _path(config["destination"]), _leaf(config["filename"])
    prefix = name.casefold() + "_"

    def outputs():
        return [
            p for p in dest.iterdir() if p.name.casefold().startswith(prefix) and p.suffix.lower() == ".wav"
        ]

    tracks = [t["name"] for t in obj["tracks"] if t.get("renderEnabled")]
    expected = len(tracks) + int(bool(config.get("exportMixDown")))
    _check(expected, "No audio outputs selected")
    stems = [s.casefold().replace(" ", "_") for s in tracks]
    _check(
        len(set(stems)) == len(stems) and not (config.get("exportMixDown") and "mixdown" in stems),
        "Rename duplicate stems first",
    )
    _check(
        not config.get("exportPitch") and config.get("aspirationFormat", "noAspiration") == "noAspiration",
        "Separate pitch/aspiration output is not supported by this export guard",
    )

    def fresh():
        _check(
            not outputs() and not (dest / (name + ".wav")).exists(),
            "Output prefix already used. Use configure_render with a fresh destination or filename.",
        )

    fresh()
    if G.IsIconic(h):
        G.ShowWindow(h, C.SW_RESTORE)
    panel = Panel(h)
    panel.show(
        EXPORT,
        (
            "将整个项目导出",
            "export the entire project",
            "render the entire project",
            "export the whole project",
        ),
    )
    values = panel.render_fields()
    _check(
        values.count(name) == 1 and sum(isinstance(v, str) and Path(v) == dest for v in values) == 1,
        "Render panel filename or folder does not match saved project. Check the panel before exporting.",
    )
    verify(h, path)
    _check(not dirty(h) and _load(path)[1] == before, "Save changes before exporting")
    fresh()
    panel.press(panel.button(EXPORT), invoke=True)
    end = time.monotonic() + timeout
    previous = None
    problem = ""
    while time.monotonic() < end:
        time.sleep(0.45)
        files = sorted(outputs())
        sizes = [(f.stat().st_size, f.stat().st_mtime_ns) for f in files]
        _check(len(files) <= expected, "More WAV files than expected. Check the export directory.")
        if len(files) == expected and previous == sizes and G.IsWindowEnabled(h):
            try:
                data = [inspect_wav(_path(str(f), ".wav")) for f in files]
            except (OSError, ValueError) as exc:
                problem = str(exc)
            else:
                if config.get("exportMixDown"):
                    _check(
                        any(f.stem.casefold() == prefix + "mixdown" for f in files),
                        "Expected mixdown missing",
                    )
                _check(
                    all(
                        x["sample_rate"] == config["sampleRate"]
                        and x["bit_depth"] == config["bitDepth"]
                        and x["channels"] == config["numChannels"]
                        for x in data
                    ),
                    "Output format differs from renderConfig. Inspect the new WAV files.",
                )
                return dict(
                    ok=True,
                    files=data,
                    stems=tracks,
                    project_path=str(path),
                    warnings=["Silent output: " + x["path"] for x in data if x["silent"]],
                )
        previous = sizes
    raise TimeoutError(
        f"Render not confirmed ({len(outputs())}/{expected} WAV). Check the render panel before retrying. {problem}"
    )


def worker(pid, fn, *args):
    import pythoncom

    try:
        exe = find_executable()
    except (OSError, ValueError) as exc:
        raise BridgeError("INSTALLATION", str(exc)) from exc
    pythoncom.CoInitialize()
    selected = SELECTED.set(pid)
    binary = EXE.set(exe)
    try:
        return fn(*args)
    finally:
        EXE.reset(binary)
        SELECTED.reset(selected)
        pythoncom.CoUninitialize()
