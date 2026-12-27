# /// script
# requires-python = ">=3.10"
# dependencies = ["pyobjc-framework-ApplicationServices", "pyobjc-framework-Cocoa", "pyobjc-framework-Quartz"]
# ///
"""通过 macOS 辅助功能读写钉钉客户端里的 OA 审批表单。只访问审批页，不读聊天。

open     打开表单，例如：open 差旅报销申请
read     列出当前表单的字段和值
history  列出表单的历史记录
set      填文本、金额或日期
pick     选下拉项；多级菜单依次写，例如：pick 部门 一级部门 二级部门
relate   选择关联审批单，按事由关键字匹配
upload   上传图片或附件
addrow   给明细表加一行
submit   提交。必须先由用户确认，且 --total 与表单金额一致
"""
import argparse
import re
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

BUNDLE = "com.alibaba.DingTalkMac"
HOME_URL = "https://aflow.dingtalk.com/dingtalk/pc/query/pchomepage.htm#/"
INPUTS = ("AXTextField", "AXTextArea")
SHOWN = {"AXStaticText": "", "AXTextField": "输入框", "AXTextArea": "输入框", "AXButton": "按钮", "AXComboBox": "下拉框", "AXCheckBox": "勾选框", "AXRadioButton": "标签页"}
ax = Q = root = pid = None


def connect():
    global ax, Q, root, pid
    if sys.platform != "darwin":
        sys.exit("只支持 macOS；其他系统按 references/dingtalk.md 用浏览器或 dws。")
    import ApplicationServices
    import Quartz
    from AppKit import NSRunningApplication

    ax, Q = ApplicationServices, Quartz
    if not ax.AXIsProcessTrusted():
        sys.exit("缺少辅助功能权限：系统设置 → 隐私与安全性 → 辅助功能，勾选当前终端或 Agent 应用。")
    apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(BUNDLE)
    if not apps:
        sys.exit("钉钉未运行，请先打开并登录钉钉。")
    if (Q.CGSessionCopyCurrentDictionary() or {}).get("CGSSessionScreenIsLocked"):
        sys.exit("屏幕已锁定，无法操作钉钉。请解锁后重试。")
    pid = apps[0].processIdentifier()
    root = ax.AXUIElementCreateApplication(pid)


def get(e, name):
    err, value = ax.AXUIElementCopyAttributeValue(e, name, None)
    return value if err == 0 else None


def walk(e):
    yield e
    for child in get(e, "AXChildren") or []:
        if get(child, "AXRole") != "AXApplication":  # 锁屏或窗口不可用时，应用会把自己列为子节点
            yield from walk(child)


def label(e):
    return str(get(e, "AXTitle") or get(e, "AXDescription") or get(e, "AXValue") or "").strip()


def number(e, attr, keys):
    m = re.search(rf"{keys[0]}:([\d.-]+) {keys[1]}:([\d.-]+)", str(get(e, attr)))
    return (float(m[1]), float(m[2])) if m else (0.0, 0.0)


def wait(check, what, seconds=12):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if result := check():
            return result
        time.sleep(0.3)
    sys.exit(f"等待超时：{what}")


def areas(route_pattern):
    """路由匹配的审批页面。审批详情和关联单选择框是独立窗口，网址相同，靠路由区分。"""
    found = []
    for w in get(root, "AXWindows") or []:
        for e in walk(w) if get(w, "AXRole") == "AXWindow" else ():
            if get(e, "AXRole") == "AXWebArea":
                url = str(get(e, "AXURL") or "")
                if "aflow.dingtalk.com" in url and re.search("#/" + route_pattern, url):
                    found.append(e)
    return found


def area():
    return next(iter(areas("(home|custom)")), None)


def route():
    a = area()
    return str(get(a, "AXURL")).split("#")[-1] if a else ""


def nodes():
    page = area()
    if page is None:
        sys.exit("读不到钉钉审批页：窗口被关闭、最小化，或当前不是审批表单。先运行 open。")
    return [(get(e, "AXRole"), label(e), e) for e in walk(page)]


def press(e):
    while e is not None:
        if "AXPress" in (ax.AXUIElementCopyActionNames(e, None)[1] or []):
            return ax.AXUIElementPerformAction(e, "AXPress") == 0
        e = get(e, "AXParent")
    sys.exit("目标无法点击，界面可能已改版。")


def key(code, flags=0):
    for down in (True, False):
        event = Q.CGEventCreateKeyboardEvent(None, code, down)
        Q.CGEventSetFlags(event, flags)
        Q.CGEventPostToPid(pid, event)
        time.sleep(0.05)


def go_home():
    if not area():
        subprocess.run(["open", "-g", "dingtalk://dingtalkclient/page/link?url=" + urllib.parse.quote(HOME_URL, safe="") + "&pc_slide=false"], check=True)
        wait(area, "钉钉打开审批页")
    if route().startswith("/home"):
        return
    items = nodes()
    tab = next(e for r, t, e in items if r == "AXRadioButton" and t == "发起审批")
    x, y = number(tab, "AXPosition", "xy")
    arrows = [e for r, t, e in items if r == "AXImage" and abs(number(e, "AXPosition", "xy")[1] - y) < 30 and 0 < number(e, "AXPosition", "xy")[0] < x]
    press(arrows[-1])
    wait(lambda: route().startswith("/home"), "返回审批首页")


def open_form(name):
    go_home()
    hits = wait(lambda: [e for r, t, e in nodes() if r == "AXStaticText" and t == name], f"首页出现表单“{name}”")
    e = hits[-1]
    for _ in range(5):  # 文字节点会接受点击但不响应，逐级点外层卡片
        ax.AXUIElementPerformAction(e, "AXPress")
        time.sleep(1)
        if route().startswith("/custom"):
            break
        e = get(e, "AXParent")
    wait(lambda: route().startswith("/custom") and any(t == "提交" for _, t, _ in nodes()), f"打开“{name}”")


def show(items):
    last = None
    for role, text, _ in items:
        if role in SHOWN and (text or role != "AXStaticText") and (role, text) != last:
            print(f"[{SHOWN[role]}] {text}" if SHOWN[role] else text)
            last = (role, text)


def match_fields(items, name, wanted):
    """items 是 (角色, 文字, 元素)。返回标签 name 下的控件；明细表里依次是第 1、2……行。

    钉钉先连着输出整行表头，再把明细表按列输出：表头后面跟着这一列每一行的
    控件，直到下一个表头。所以表头从“报销明细”后面那一行读取。
    """
    def plain(i):
        return items[i][1].lstrip("*") if items[i][0] == "AXStaticText" else ""

    controls = (*INPUTS, "AXComboBox", "AXButton")
    headers = set()
    start = next((i for i in range(len(items)) if plain(i) == "报销明细"), None)
    if start is not None:
        for i in range(start + 1, len(items)):
            if items[i][0] in controls or plain(i).isdigit():
                break
            if plain(i) not in ("", "报销明细"):
                headers.add(plain(i))
    found = []
    for i in range(len(items)):
        if plain(i) != name:
            continue
        for j in range(i + 1, len(items)):
            role, text, e = items[j]
            if wanted(role, text):
                if e not in found:
                    found.append(e)
                if name not in headers:
                    break
            elif name in headers:
                if plain(j) in headers - {name} or plain(j).startswith("总报销金额"):
                    break
            elif role in controls or plain(j) not in ("", name):
                break
    return found


def nth(found, name, row):
    if len(found) < row:
        sys.exit(f"没找到字段“{name}”（第 {row} 个，共 {len(found)} 个）")
    return found[row - 1]


def control(name, roles, row=1):
    return nth(match_fields(nodes(), name, lambda r, t: r in roles), name, row)


def calendar_days(items):
    """已打开的日历里的 (日期, 元素)。日历排在“保存草稿”之后，只看这之后的，避免误中明细表自己的单元格。"""
    start = next((i for i, (_, t, _) in enumerate(items) if t == "保存草稿"), len(items))
    return [(t, e) for r, t, e in items[start:] if r == "AXCell" and re.fullmatch(r"\d{4}-\d\d-\d\d", t)]


def pick_day(name, day, row):
    press(control(name, INPUTS, row))
    days = wait(lambda: calendar_days(nodes()), f"“{name}”的日历打开")
    hit = next((e for t, e in days if t == day), None)
    if hit is None:
        # shortcut: 不翻页，翻页按钮没有文字标签；在真机上确认按钮顺序后再加
        sys.exit(f"“{name}”没有写入：直接写入后是空值，当前日历（{days[0][0]} 至 {days[-1][0]}）里又没有 {day}。请在钉钉里手动选择。")
    press(hit)
    time.sleep(0.5)


def set_value(name, value, row=1):
    e = control(name, INPUTS, row)
    ax.AXUIElementPerformAction(e, "AXPress")
    ax.AXUIElementSetAttributeValue(e, "AXFocused", True)
    ax.AXUIElementSetAttributeValue(e, "AXValue", value)
    time.sleep(0.4)
    date = re.fullmatch(r"\d{4}-\d\d-\d\d( \d\d:\d\d)?", value)
    if date:
        key(36)  # 日期控件要按回车才生效
        time.sleep(0.5)
    got = str(get(control(name, INPUTS, row), "AXValue") or "")
    if date and not date[1] and not got:  # 日期控件有时会丢弃直接写入的值，改为点日历
        pick_day(name, value, row)
        got = str(get(control(name, INPUTS, row), "AXValue") or "")
    if got.replace(",", "") != value:
        sys.exit(f"“{name}”写入后读到的是“{got}”，不是“{value}”")
    print(f"{name} = {got}")


def pick(name, options, row=1):
    press(control(name, ("AXTextField", "AXComboBox"), row))
    for option in options:
        hit = wait(lambda: [e for r, t, e in nodes() if t == option and r in ("AXMenuItem", "AXStaticText") and number(e, "AXSize", "wh")[0] > 0], f"出现选项“{option}”")
        press(hit[-1])
        time.sleep(0.6)
    print(f"{name} → {' / '.join(options)}（用 read 核对）")


def button_after(name, text, row=1):
    return nth(match_fields(nodes(), name, lambda r, t: r in ("AXButton", "AXStaticText") and t.startswith(text)), name, row)


def pickers():
    return areas("approvalSelect")


def picker_nodes(page):
    return [(get(e, "AXRole"), label(e), e) for e in walk(page)]


def close_pickers():
    for page in pickers():
        press(next(e for r, t, e in picker_nodes(page) if r == "AXButton" and t.replace(" ", "") == "取消"))
    wait(lambda: not pickers(), "关闭关联审批单窗口")


def relate(name, keywords):
    if pickers():
        close_pickers()
    press(button_after(name, "请选择"))
    page = wait(pickers, "关联审批单窗口")[0]
    for word in keywords:
        hits = wait(lambda: [e for r, t, e in picker_nodes(page) if r == "AXStaticText" and "事由" in t and word in t], f"列表里出现“{word}”")
        if len(hits) != 1:
            close_pickers()
            sys.exit(f"“{word}”匹配到 {len(hits)} 张审批单，请换更精确的关键字")
        # 行内文字不可点；勾选框与文字没有父子关系，按纵向位置找同一行的
        y = number(hits[0], "AXPosition", "xy")[1]
        box = min((e for r, _, e in picker_nodes(page) if r == "AXCheckBox"), key=lambda e: abs(number(e, "AXPosition", "xy")[1] - y))
        press(box)
        time.sleep(0.6)
        if str(get(box, "AXValue")) != "1":
            close_pickers()
            sys.exit(f"没能勾选“{word}”")
    press(next(e for r, t, e in picker_nodes(page) if r == "AXButton" and t.replace(" ", "") == "确定"))
    wait(lambda: not pickers(), "关联审批单窗口关闭")
    print("已选择，用 read 核对关联的审批单")


def front_pid():
    for w in Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements, 0):
        if w["kCGWindowLayer"] == 0 and w["kCGWindowBounds"]["Height"] > 100:
            return w["kCGWindowOwnerPID"]


def activate(target):
    from AppKit import NSRunningApplication

    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(target) if target else None
    if app:
        app.activateWithOptions_(2)
        ax.AXUIElementSetAttributeValue(ax.AXUIElementCreateApplication(target), "AXFrontmost", True)


def file_panels():
    found, stack = [], list(get(root, "AXWindows") or [])
    while stack:
        for child in get(stack.pop(), "AXChildren") or []:
            if get(child, "AXRole") == "AXSheet":
                found.append(child)
                stack.append(child)
    return found


def source_choices(text):
    """附件控件先弹出“本地图片 / 本地文件 / 钉盘”小窗口。返回其中文字为 text 的按钮。"""
    return [e for w in get(root, "AXWindows") or [] if get(w, "AXRole") == "AXWindow" and number(w, "AXSize", "wh")[0] < 500
            and any(label(x) == "选择本地文件上传" for x in walk(w)) for e in walk(w) if label(e) == text and get(e, "AXRole") in ("AXRadioButton", "AXButton")]


def confirm_dialog(filename):
    """附件传完后钉钉还会弹出“上传文件”窗口。文件名对得上且已传完时，返回其中的“确定”。"""
    for w in get(root, "AXWindows") or []:
        if get(w, "AXRole") == "AXWindow" and number(w, "AXSize", "wh")[0] < 500:
            items = [(get(e, "AXRole"), label(e), e) for e in walk(w)]
            texts = [t for _, t, _ in items]
            if filename in texts and "上传完成" in texts:
                return next((e for r, t, e in items if r == "AXButton" and t == "确定"), None)
    return None


def front_key(code, flags=0):
    """文件窗口只认真实按键。钉钉不在最前就停止，避免按到用户的其他应用里。"""
    if front_pid() != pid:
        sys.exit("钉钉不在最前，已停止上传。文件窗口可能还开着，请关掉后重试。")
    for down in (True, False):
        event = Q.CGEventCreateKeyboardEvent(None, code, down)
        Q.CGEventSetFlags(event, flags)
        Q.CGEventPost(Q.kCGHIDEventTap, event)
        time.sleep(0.05)


def front_click(e):
    """真实鼠标点击，点完把指针放回原处。目标位置最上层不是钉钉时停止。"""
    (x, y), (_, h) = number(e, "AXPosition", "xy"), number(e, "AXSize", "wh")
    x, y = x + 12, y + h / 2
    for w in Q.CGWindowListCopyWindowInfo(Q.kCGWindowListOptionOnScreenOnly | Q.kCGWindowListExcludeDesktopElements, 0):
        b = w["kCGWindowBounds"]
        if w["kCGWindowLayer"] < 20 and b["X"] <= x <= b["X"] + b["Width"] and b["Y"] <= y <= b["Y"] + b["Height"]:
            if w["kCGWindowOwnerPID"] != pid:
                sys.exit("钉钉窗口被挡住，已停止上传。")
            break
    home = Q.CGEventGetLocation(Q.CGEventCreate(None))
    for kind, point in ((Q.kCGEventMouseMoved, (x, y)), (Q.kCGEventLeftMouseDown, (x, y)), (Q.kCGEventLeftMouseUp, (x, y)), (Q.kCGEventMouseMoved, home)):
        Q.CGEventPost(Q.kCGHIDEventTap, Q.CGEventCreateMouseEvent(None, kind, point, Q.kCGMouseButtonLeft))
        time.sleep(0.08)


def shown(name, text):
    """text 是否为附件 name 的显示名。钉钉把长文件名缩短成“前 8 个字符...扩展名”，例如 20260102....pdf。"""
    m = re.fullmatch(r"(.+?)\.\.\.(\.\w+)", text)
    return name in text or bool(m and name.startswith(m[1]) and name.endswith(m[2]))


def upload(name, files, row=1):
    paths = [Path(f).expanduser().resolve(strict=True) for f in files]
    previous = front_pid()
    for path in paths:
        def uploaded():
            # 日常费用明细表里的附件（含图片）显示文件名；读不到文件名的控件看按钮所在区域是否变高
            return sum(shown(path.name, t) for _, t, _ in nodes()), number(button_after(name, "添加", row), "AXSize", "wh")[1]

        for leftover in source_choices("取消"):
            press(leftover)
        if file_panels():
            sys.exit("钉钉已经开着一个文件窗口，请先关掉它。")
        before = uploaded()
        press(button_after(name, "添加", row))
        wait(lambda: file_panels() or source_choices("选择本地文件上传"), "文件选择窗口")
        try:
            activate(pid)
            wait(lambda: front_pid() == pid, "钉钉切到最前", 5)
            if not file_panels():
                time.sleep(0.5)
                front_click(source_choices("选择本地文件上传")[0])  # 这个窗口只响应真实点击
                wait(file_panels, "文件选择窗口")
            front_key(5, Q.kCGEventFlagMaskCommand | Q.kCGEventFlagMaskShift)  # ⌘⇧G 前往路径
            wait(lambda: len(file_panels()) > 1, "“前往文件夹”输入框", 5)
            field = get(root, "AXFocusedUIElement")
            if get(field, "AXIdentifier") != "PathTextField":
                sys.exit("没有定位到路径输入框，已停止上传。")
            ax.AXUIElementSetAttributeValue(field, "AXValue", str(path))
            time.sleep(0.8)
            front_key(36)
            wait(lambda: len(file_panels()) == 1, "定位到文件", 5)
            time.sleep(0.5)
            front_key(36)
            wait(lambda: not file_panels(), "文件窗口关闭", 5)
        finally:
            activate(previous)
        if wait(lambda: confirm_dialog(path.name) or uploaded() > before, f"上传 {path.name}", 60) is not True:
            press(confirm_dialog(path.name))
        wait(lambda: uploaded()[0] > before[0] or uploaded()[1] > before[1], f"表单里出现 {path.name}")
        print(f"已上传 {path.name}")


def add_row():
    items = nodes()
    end = next((i for i, (r, t, _) in enumerate(items) if r == "AXStaticText" and t.startswith("总报销金额")), None)
    if end is None:
        sys.exit("当前表单没有明细表")
    press([e for r, t, e in items[:end] if r == "AXButton" and t == "添加"][-1])
    time.sleep(1)
    print("已添加一行")


def submit(form, total):
    items = nodes()
    texts = [t for _, t, _ in items]
    if form not in texts:
        sys.exit(f"当前表单不是“{form}”")
    amount = next((n for n in ("总报销金额（元）", "报销金额（元）") if n in texts), None)
    if amount:
        got = str(get(control(amount, INPUTS), "AXValue") or "").replace(",", "")
        if total is None or not got or abs(float(got) - total) > 0.005:
            sys.exit(f"{amount} 是“{got}”，--total 是 {total}，未提交")
    press([e for _, t, e in items if t == "提交"][-1])
    time.sleep(3)
    show(nodes())
    print("已点击提交。用 history 查到审批编号才算成功；没查到之前不要再次提交。")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    for cmd in ("open", "history"):
        sub.add_parser(cmd).add_argument("form")
    sub.add_parser("read")
    sub.add_parser("addrow")
    for cmd in ("set", "pick"):
        s = sub.add_parser(cmd)
        s.add_argument("label")
        s.add_argument("value", nargs="+" if cmd == "pick" else None)
        s.add_argument("--row", type=int, default=1)
    s = sub.add_parser("relate")
    s.add_argument("label")
    s.add_argument("keyword", nargs="+")
    s = sub.add_parser("upload")
    s.add_argument("label")
    s.add_argument("file", nargs="+")
    s.add_argument("--row", type=int, default=1)
    s = sub.add_parser("submit")
    s.add_argument("form")
    s.add_argument("--total", type=float)
    a = p.parse_args()
    connect()
    if a.cmd == "open":
        open_form(a.form)
        show(nodes())
    elif a.cmd == "history":
        open_form(a.form)
        press(next(e for r, t, e in nodes() if r == "AXRadioButton" and t == "历史记录"))
        wait(lambda: any(t == "查询" for _, t, _ in nodes()), "历史记录")
        time.sleep(1.5)
        show(nodes())
    elif a.cmd == "read":
        show(nodes())
    elif a.cmd == "set":
        set_value(a.label, a.value, a.row)
    elif a.cmd == "pick":
        pick(a.label, a.value, a.row)
    elif a.cmd == "addrow":
        add_row()
    elif a.cmd == "relate":
        relate(a.label, a.keyword)
    elif a.cmd == "upload":
        upload(a.label, a.file, a.row)
    elif a.cmd == "submit":
        submit(a.form, a.total)


if __name__ == "__main__":
    main()
