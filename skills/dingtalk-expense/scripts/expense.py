# /// script
# requires-python = ">=3.10"
# dependencies = ["pypdfium2"]
# ///
"""报销材料：汇总发票 → 填《差旅报销明细》→ 出图 → 按目录归档。

plan    读取发票，输出计划 JSON（不写入报销目录）
build   按确认后的计划生成 xlsx/png，并把发票复制到各目录
attach  把 OA 导出的 PDF 存入对应目录
archive 报销到账后，把该次目录移入“已报销”
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from xml.sax.saxutils import escape

import invoices

CONFIG = Path.home() / ".config" / "dingtalk-expense" / "config.json"
FOLDERS = {"rail": "交通", "ride": "交通", "ride_sheet": "交通", "hotel": "酒店"}
COLUMNS = {"rail": "J", "ride": "N", "hotel": "O"}
ZIP_NAMES = {"rail": "铁路电子客票", "ride": "滴滴出行", "hotel": "酒店"}
MAX_FILES = 9  # OA 表单规定：超过 9 份上传压缩包
CENT = Decimal("0.01")


def config():
    if not CONFIG.exists():
        sys.exit(f"缺少配置 {CONFIG}，按 references/setup.md 创建。")
    c = json.loads(CONFIG.read_text(encoding="utf-8"))
    c["root"] = Path(c["root"]).expanduser()
    c["template"] = c["root"] / c.get("template", "差旅报销明细-示例.xlsx")
    return c


def money(value):
    return Decimal(str(value or 0)).quantize(CENT, ROUND_HALF_UP)


def period(start, end):
    s, e = date.fromisoformat(start), date.fromisoformat(end)
    return f"{s:%y.%m.%d}" + ("" if s == e else f"~{e:%m.%d}")


def allowance_days(start, end, items):
    """按自然日计；出发当天首班火车晚于 12:00，当天算半天。退票不算出发。"""
    days = Decimal((date.fromisoformat(end) - date.fromisoformat(start)).days + 1)
    trains = sorted(i["depart"] for i in items if i["kind"] == "rail" and not i.get("refund") and i.get("depart") and i["dates"] == [start])
    return float(days - Decimal("0.5")) if trains and trains[0] > "12:00" else float(days)


def upper(value):
    """与模板 F16 的公式结果一致。"""
    digits, value = "零壹贰叁肆伍陆柒捌玖", money(value)
    yuan, cents = int(value), int(value * 100) % 100
    if not value:
        return ""
    text, zero = "", False
    for i, ch in enumerate(reversed(str(yuan))):
        if i % 4 == 0 and i:
            text = "万亿"[i // 4 - 1] + text.lstrip("万") if yuan // 10**i % 10**4 else text
        if ch == "0":
            zero = bool(text) and text[0] not in "零万亿"
            text = ("零" if zero else "") + text
        else:
            text = digits[int(ch)] + ["", "拾", "佰", "仟"][i % 4] + text
    text = text + "圆" if yuan else ""
    jiao, fen = divmod(cents, 10)
    text += f"{digits[jiao]}角" if jiao else ("零" if fen and yuan else "")
    return "人民币" + text + (f"{digits[fen]}分" if fen else "整")


def summarize(rows, days, rate=50):
    totals = [sum((money(r.get(k)) for k in ("rail", "ride", "hotel")), Decimal(0)) for r in rows]
    allowance = money(Decimal(str(days)) * rate)
    rail = sum((money(r.get("rail")) for r in rows), Decimal(0))
    return {"rows": totals, "allowance": allowance, "total": sum(totals, allowance),
            "tax9": (rail / Decimal("1.09") * Decimal("0.09"))}


def set_cell(xml, ref, value, formula=None):
    """只改一个单元格，保留模板原有样式和公式。"""
    pattern = re.compile(rf'<c r="{ref}"([^>/]*)(?:/>|>(.*?)</c>)', re.S)
    m = pattern.search(xml)
    if not m:
        raise ValueError(f"模板缺少单元格 {ref}")
    style = re.search(r's="\d+"', m[1])
    old = re.search(r"<f>.*?</f>", m[2] or "", re.S)
    f = f"<f>{escape(formula)}</f>" if formula else (old[0] if old else "")
    attrs = f' r="{ref}"' + (f" {style[0]}" if style else "")
    if value is None:
        cell = f"<c{attrs}/>"
    elif isinstance(value, str):
        cell = f'<c{attrs} t="str">{f}<v>{escape(value)}</v></c>' if f else f'<c{attrs} t="inlineStr"><is><t>{escape(value)}</t></is></c>'
    else:
        cell = f"<c{attrs}>{f}<v>{value}</v></c>"
    return xml[: m.start()] + cell + xml[m.end():]


def write_sheet(template, target, rows, days):
    if len(rows) > 7:
        sys.exit("模板只有 7 行行程，请拆成多次报销。")
    s = summarize(rows, days)
    with zipfile.ZipFile(invoices.ensure_local(template)) as src:
        parts = {n: src.read(n) for n in src.namelist()}
    name = "xl/worksheets/sheet1.xml"
    xml = parts[name].decode("utf-8")
    for i, row in enumerate(rows):
        n = 7 + i
        for col, value in zip("BCDE", (row["start"], row["end"], row["from"], row["to"])):
            xml = set_cell(xml, f"{col}{n}", value)
        for col, value in (("I", row.get("rail_count")), ("J", row.get("rail")), ("N", row.get("ride")), ("O", row.get("hotel"))):
            xml = set_cell(xml, f"{col}{n}", Decimal(str(value)) if value else None)
        xml = set_cell(xml, f"P{n}", s["rows"][i], f"G{n}+H{n}+J{n}+L{n}+M{n}+N{n}+O{n}")
    for ref, value in (("G14", days), ("I14", s["allowance"]), ("F15", s["total"]), ("F16", upper(s["total"])), ("P15", s["tax9"])):
        xml = set_cell(xml, ref, value)
    parts[name] = xml.encode("utf-8")
    # 新增公式后旧的计算链会不完整，删掉让 Excel 重建
    parts.pop("xl/calcChain.xml", None)
    for part, pat in (("[Content_Types].xml", rb"<Override[^>]*calcChain[^>]*/>"), ("xl/_rels/workbook.xml.rels", rb"<Relationship [^>]*calcChain[^>]*/>")):
        parts[part] = re.sub(pat, b"", parts[part])
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
        for n, data in parts.items():
            out.writestr(n, data)


BROWSERS = ["Google Chrome", "Microsoft Edge", "Chromium", "Brave Browser"]
FONTS = Path("/Applications/Microsoft Excel.app/Contents/Resources/DFonts")


def render(xlsx, png):
    """macOS：Quick Look 转 HTML，再用无界面浏览器截图。返回是否成功。"""
    browser = next((p for b in BROWSERS if (p := Path(f"/Applications/{b}.app/Contents/MacOS/{b}")).exists()), None)
    if sys.platform != "darwin" or not browser:
        return False
    png.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["qlmanage", "-p", "-o", tmp, str(xlsx)], capture_output=True, timeout=30, check=True)
        page = next(Path(tmp).glob("*/Preview.html"))
        html = page.read_text(encoding="utf-8")
        font = "".join(f'@font-face{{font-family:等线;font-weight:{w};src:url("{(FONTS / f).as_uri()}")}}' for f, w in (("Deng.ttf", "normal"), ("Dengb.ttf", "bold")) if (FONTS / f).exists())
        html = re.sub(r"(border(?:-\w+)?-width:)(?:solid|medium)", r"\g<1>1.5px", html).replace("</head>", f"<style>{font}body{{margin:8px;background:#fff}}</style></head>", 1)
        page.write_text(html, encoding="utf-8")
        width = int((re.search(r"width=(\d+)", html) or [0, 833])[1]) + 40
        with zipfile.ZipFile(xlsx) as z:
            height = int(sum(map(float, re.findall(r'<row [^>]*?ht="([\d.]+)"', z.read("xl/worksheets/sheet1.xml").decode())))) + 20
        subprocess.run([str(browser), "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={tmp}/profile", "--allow-file-access-from-files",
                        "--hide-scrollbars", "--force-device-scale-factor=2.5", f"--window-size={width},{height}", f"--screenshot={png}", page.as_uri()],
                       capture_output=True, timeout=60)
    # Chrome 写完截图后偶尔以非零码退出，以图片是否完整为准
    return png.exists() and png.read_bytes().endswith(b"IEND\xaeB`\x82")


def unique(items):
    seen, out = set(), []
    for i in items:
        key = i["number"] or i["file"]
        if i["kind"] == "ride_sheet" or key not in seen:
            out.append(i)
        seen.add(key)
    return out


def plan(args):
    c = config()
    items = unique(invoices.read(args.files, c.get("tax_id")))
    warnings = [f"{i['file']}：{w}" for i in items for w in i["warnings"]]
    base = {"kind": args.kind, "start": args.start, "end": args.end, "reason": args.reason, "items": items, "warnings": warnings}
    out = [i for i in items if any(not args.start <= d <= args.end for d in i["dates"])]
    warnings += [f"{i['file']}：日期 {i['dates']} 不在 {args.start}~{args.end} 内" for i in out]
    if args.kind == "travel":
        if not args.city:
            sys.exit("市外差旅需要 --city。")
        pick = lambda kind: [i for i in items if i["kind"] == kind]
        total = lambda kind: float(sum((money(i["amount"]) for i in pick(kind)), Decimal(0)))
        row = {"start": args.start, "end": args.end, "from": c["origin"], "to": args.city,
               "rail_count": len(pick("rail")), "rail": total("rail"), "ride": total("ride"), "hotel": total("hotel")}
        days = allowance_days(args.start, args.end, items)
        base |= {"city": args.city, "rows": [row], "days": days, "total": float(summarize([row], days)["total"])}
        if any(i.get("refund") for i in items):
            warnings.append("含退票费，事由里需说明退票原因")
    else:
        days = {}
        for i in items:
            if i["kind"] == "ride":
                if len(i["dates"]) != 1:
                    warnings.append(f"{i['file']}：一张发票含多天行程，无法按天拆分，请重新按天开票或由用户决定")
                days.setdefault(i["dates"][0] if i["dates"] else args.start, []).append(i)
        base["rows"] = [{"date": d, "detail": args.reason, "category": "市内交通费", "amount": float(sum((money(i["amount"]) for i in v), Decimal(0))),
                         "files": [i["file"] for i in v]} for d, v in sorted(days.items())]
        base["total"] = float(sum((money(r["amount"]) for r in base["rows"]), Decimal(0)))
    warnings += [f"{i['file']}：类型未识别，未计入合计" for i in items if i["kind"] == "other"]
    print(json.dumps(base, ensure_ascii=False, indent=1))


def put(data, target):
    """写入文件；同名但内容不同则停止，绝不覆盖用户文件。"""
    if target.exists():
        if invoices.ensure_local(target).read_bytes() == data:
            return
        sys.exit(f"已存在内容不同的文件，未覆盖：{target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def check_travel(p):
    """计划里的分行金额必须和票面合计一致，防止改计划时漏票。"""
    for kind in COLUMNS:
        want = sum((money(i["amount"]) for i in p["items"] if i["kind"] == kind), Decimal(0))
        got = sum((money(r.get(kind)) for r in p["rows"]), Decimal(0))
        if want != got:
            sys.exit(f"{ZIP_NAMES[kind]}：分行合计 {got} 与票面合计 {want} 不一致，未生成。")
    if sum(r.get("rail_count") or 0 for r in p["rows"]) != sum(i["kind"] == "rail" for i in p["items"]):
        sys.exit("火车票份数与票面数量不一致，未生成。")


def build(args):
    c, p = config(), json.loads(Path(args.plan).read_text(encoding="utf-8"))
    root, label = c["root"], period(p["start"], p["end"])
    data = {}
    for source in {i["source"] for i in p["items"]}:
        data |= {n: b for n, b, _ in invoices.load([source])}
    files = {i["file"]: data[i["file"]] for i in p["items"]}
    result = {"files": []}
    if p["kind"] == "travel":
        check_travel(p)
        trip = f"{label} {p['city']}"
        stem = f"{c['team']}-{c['name']}-差旅报销明细-{label}"
        sheet = root / "报销明细" / trip / f"{stem}.xlsx"
        if sheet.exists() and not args.replace_sheet:
            sys.exit(f"明细已存在：{sheet}。确认要重做时加 --replace-sheet。")
        for i in p["items"]:
            if i["kind"] in FOLDERS:
                put(files[i["file"]], root / FOLDERS[i["kind"]] / trip / i["file"])
        for name, content in files.items():
            put(content, root / "打印" / trip / name)
        if any(str(i["source"]).lower().endswith(".zip") for i in p["items"]):
            for kind, title in ZIP_NAMES.items():
                group = [i for i in p["items"] if i["kind"] == kind]
                if group:
                    amount = sum((money(i["amount"]) for i in group), Decimal(0))
                    names = [i["file"] for i in p["items"] if i["kind"] == kind or (kind == "ride" and i["kind"] == "ride_sheet")]
                    target = root / FOLDERS[kind] / trip / f"{title}_共{len(group)}张_总金额{amount}元.zip"
                    if not target.exists():
                        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
                            for n in names:
                                z.writestr(n, files[n])
        write_sheet(c["template"], sheet, p["rows"], p["days"])
        png = sheet.with_suffix(".png")
        result |= {"trip": trip, "xlsx": str(sheet), "png": str(png) if render(sheet, png) else None,
                   "total": str(summarize(p["rows"], p["days"])["total"])}
        folder = root / "打印" / trip
    else:
        s, e = date.fromisoformat(p["start"]), date.fromisoformat(p["end"])
        trip = f"{s:%y}.{s.month}.{s:%d}" + ("" if s == e else f"~{e.month}.{e:%d}")
        base = root / "日常费用报销申请" / trip
        folder = base / "报销"
        for r in p["rows"]:
            d = date.fromisoformat(r["date"])
            for name in r["files"]:
                pair = [name] + [i["file"] for i in p["items"] if i["kind"] == "ride_sheet" and i["file"].startswith(Path(name).stem)]
                for n in pair:
                    put(files[n], base / f"{d.month}.{d:%d} {r['detail'].replace('/', '&')}" / n)
        for name, content in files.items():
            put(content, folder / name)
        result |= {"trip": trip, "total": p["total"]}
    if len(files) > MAX_FILES:
        bundle = Path(tempfile.mkdtemp(prefix="dingtalk-expense-")) / f"{trip}.zip"
        with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as z:
            for name, content in files.items():
                z.writestr(name, content)
        result["files"] = [str(bundle)]
    else:
        result["files"] = [str(folder / n) for n in files]
    print(json.dumps(result, ensure_ascii=False, indent=1))


def attach(args):
    root, data = config()["root"], Path(args.pdf).read_bytes()
    daily = root / "日常费用报销申请" / args.trip
    kind = "日常费用报销申请" if daily.is_dir() else "差旅报销申请"
    targets = [daily / "报销"] if daily.is_dir() else [root / "报销明细" / args.trip, root / "打印" / args.trip]
    for folder in targets:
        if not folder.is_dir():
            sys.exit(f"目录不存在：{folder}")
        put(data, folder / f"{config()['name']}提交的{kind}.pdf")
        print(folder)


def archive(args):
    root = config()["root"]
    moves = [(root / k / args.trip, root / k / "已报销" / args.trip) for k in ("交通", "酒店", "报销明细", "打印")]
    moves = [(a, b) for a, b in moves if a.is_dir()]
    if not moves:
        sys.exit(f"没有找到 {args.trip}")
    if clash := [str(b) for _, b in moves if b.exists()]:
        sys.exit(f"“已报销”里已有同名目录，未移动：{clash}")
    for a, b in moves:
        b.parent.mkdir(exist_ok=True)
        shutil.move(a, b)
        print(b)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(required=True)
    a = sub.add_parser("plan")
    a.add_argument("kind", choices=["travel", "daily"])
    a.add_argument("files", nargs="+", help="PDF、zip 或目录")
    a.add_argument("--start", required=True, help="YYYY-MM-DD")
    a.add_argument("--end", required=True, help="YYYY-MM-DD")
    a.add_argument("--city")
    a.add_argument("--reason", required=True)
    a.set_defaults(run=plan)
    a = sub.add_parser("build")
    a.add_argument("plan")
    a.add_argument("--replace-sheet", action="store_true", help="重做已存在的 xlsx/png")
    a.set_defaults(run=build)
    a = sub.add_parser("attach")
    a.add_argument("trip")
    a.add_argument("pdf")
    a.set_defaults(run=attach)
    a = sub.add_parser("archive")
    a.add_argument("trip")
    a.set_defaults(run=archive)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
