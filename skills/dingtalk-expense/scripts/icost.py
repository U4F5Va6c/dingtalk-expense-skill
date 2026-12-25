# /// script
# requires-python = ">=3.10"
# dependencies = ["pyobjc-framework-ApplicationServices", "pyobjc-framework-Cocoa"]
# ///
"""只读导出 iCost（macOS 版）“未报销”列表为 JSON。不修改任何账目。"""
import json
import re
import sys
import time

ROW = re.compile(r"^(?P<category>.+?), (?P<md>\d\d-\d\d)(?: · (?P<note>.*))?, ¥(?P<amount>[\d,]+\.\d\d)(?:, (?P<account>.*))?$", re.S)
MONTH = re.compile(r"^(\d{4})/(\d\d)$")
TOTAL = re.compile(r"^待报销: ¥([\d,]+\.\d\d)$")


def parse(snapshots):
    """合并多次滚动的文本快照。每组合计与明细之和一致才算 complete。"""
    rows, totals, unparsed = {}, {}, set()
    for texts in snapshots:
        month, seen, earlier = None, {}, list(totals)
        for text in texts:
            if m := MONTH.match(text):
                month = f"{m[1]}-{m[2]}"
            elif (m := TOTAL.match(text)) and month:
                totals[month] = float(m[1].replace(",", ""))
            elif m := ROW.match(text):
                # 往下滚动后组标题可能已移出屏幕，取之前最后见到的同月份分组（不同年份会有相同月份）
                key = month if month and month[5:] == m["md"][:2] else next((k for k in reversed(earlier) if k[5:] == m["md"][:2]), None)
                if key is None:
                    unparsed.add(text)
                    continue
                seen[(key, text)] = seen.get((key, text), 0) + 1
            elif "¥" in text:
                unparsed.add(text)
        for key, count in seen.items():
            rows[key] = max(rows.get(key, 0), count)
    items = []
    for (month, text), count in rows.items():
        m = ROW.match(text)
        item = {"date": f"{month[:4]}-{m['md']}", "category": m["category"], "note": m["note"] or "",
                "amount": float(m["amount"].replace(",", "")), "account": m["account"] or ""}
        items += [item] * count
    items.sort(key=lambda i: i["date"])
    groups = {k: {"total": v, "rows": round(sum(i["amount"] for i in items if i["date"].startswith(k)), 2)} for k, v in totals.items()}
    return {"complete": bool(groups) and not unparsed and all(abs(g["total"] - g["rows"]) < 0.005 for g in groups.values()),
            "groups": groups, "items": items, "unparsed": sorted(unparsed)}


def main():
    if sys.platform != "darwin":
        sys.exit("iCost 读取只支持 macOS；其他系统请让用户提供待报销清单。")
    import ApplicationServices as ax
    from AppKit import NSRunningApplication

    if not ax.AXIsProcessTrusted():
        sys.exit("缺少辅助功能权限：系统设置 → 隐私与安全性 → 辅助功能，勾选当前终端或 Agent 应用。")
    apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_("com.gostraight.smallAccountBook")
    if not apps:
        sys.exit("iCost 未运行，请先打开 iCost。")
    root = ax.AXUIElementCreateApplication(apps[0].processIdentifier())

    def get(e, name):
        err, value = ax.AXUIElementCopyAttributeValue(e, name, None)
        return value if err == 0 else None

    def walk(e):
        yield e
        for child in get(e, "AXChildren") or []:
            if get(child, "AXRole") != "AXApplication":  # 锁屏时应用会把自己列为子节点
                yield from walk(child)

    def label(e):
        return str(get(e, "AXDescription") or get(e, "AXTitle") or get(e, "AXValue") or "")

    def find(role, text, top=root):
        return [e for e in walk(top) if get(e, "AXRole") == role and label(e) == text]

    opened = False
    tab = find("AXRadioButton", "未报销")
    if not tab:
        entry = find("AXStaticText", "待报销")
        if not entry:
            sys.exit("没找到“待报销”入口：请在 iCost 打开“统计”页后重试。")
        ax.AXUIElementPerformAction(entry[-1], "AXPress")
        opened = True
        for _ in range(20):
            time.sleep(0.3)
            if tab := find("AXRadioButton", "未报销"):
                break
        else:
            sys.exit("“待报销”列表没有打开。")
    # 标题栏和列表是兄弟节点：向上找到同时含“关闭”和分组合计的那一层
    panel = None
    for _ in range(20):
        node = tab[0]
        while node is not None and get(node, "AXRole") != "AXWindow":
            if any(TOTAL.match(label(e)) for e in walk(node)) and find("AXButton", "关闭", node):
                panel = node
                break
            node = get(node, "AXParent")
        if panel is not None:
            break
        time.sleep(0.3)
    if panel is None:
        sys.exit("待报销列表为空，或 iCost 界面已改版。")

    def screen():
        return [(label(e), e) for e in walk(panel) if get(e, "AXRole") in ("AXStaticText", "AXHeading")]

    def scroll(pick):
        """滚到当前屏的第一行或最后一行；内容不再变化表示到头。"""
        cells = screen()
        rows = [e for t, e in cells if ROW.match(t)]
        if not rows:
            return False
        ax.AXUIElementPerformAction(rows[pick], "AXScrollToVisible")
        time.sleep(0.6)
        return [t for t, _ in screen()] != [t for t, _ in cells]

    # shortcut: 上下各最多滚动 40 屏，待报销超过几百笔时再调大
    top = any(not scroll(0) for _ in range(40))
    snapshots, bottom = [[t for t, _ in screen()]], False
    for _ in range(40):
        if not scroll(-1):
            bottom = True
            break
        snapshots.append([t for t, _ in screen()])
    result = parse(snapshots)
    result["complete"] = result["complete"] and top and bottom
    if opened:
        ax.AXUIElementPerformAction(find("AXButton", "关闭", panel)[0], "AXPress")
    print(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
