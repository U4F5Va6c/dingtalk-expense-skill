# /// script
# requires-python = ">=3.10"
# dependencies = ["pypdfium2"]
# ///
"""读取发票 PDF（或 QQ 邮箱下载的 zip），输出 JSON。只读，不移动文件。"""
import io
import json
import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

DATALESS = 0x40000000  # macOS SF_DATALESS：文件只在 iCloud，读取会报 Resource deadlock avoided


def ensure_local(path, timeout=30):
    """触发 iCloud 下载并等待；非 macOS 或已在本地时直接返回。"""
    path = Path(path)
    if not getattr(path.stat(), "st_flags", 0) & DATALESS:
        return path
    subprocess.run(["brctl", "download", str(path)], check=False, capture_output=True)
    deadline = time.time() + timeout
    while path.stat().st_flags & DATALESS:
        if time.time() > deadline:
            raise TimeoutError(f"iCloud 下载超时：{path}")
        time.sleep(0.3)
    return path


def parse(text, name=""):
    """从 PDF 文本识别一张票据。kind: rail / ride / ride_sheet / hotel / other。"""
    t = text.replace("\r", "")
    flat = re.sub(r"\s+", "", t)
    out = {"file": name, "kind": "other", "amount": None, "number": None, "dates": [], "warnings": []}
    amounts = [float(a.replace(",", "")) for a in re.findall(r"[¥￥]([\d,]+\.\d\d)", flat)]
    # 部分版式的号码不紧跟标签；备注里的银行账号也可能是 20 位，要排除
    bare = re.findall(r"(?<!\d)\d{20}(?!\d)", re.sub(r"账号[：:]\s*\d+", "", t))
    numbers = list(dict.fromkeys(re.findall(r"发票号码[：:]?\s*(\d{20})(?!\d)", t) or bare[:1]))
    out["number"] = numbers[0] if numbers else None
    if len(numbers) > 1:
        out["warnings"].append(f"一个 PDF 里有 {len(numbers)} 张发票，金额只算了一张，请拆成单张")
    if "TRIPTABLE" in flat or "行程起止日期" in flat:
        out["kind"] = "ride_sheet"
        if m := re.search(r"合计([\d,]+\.\d\d)元", flat):
            out["amount"] = float(m[1].replace(",", ""))
        if m := re.search(r"行程起止日期[：:](\d{4}-\d\d-\d\d)至(\d{4}-\d\d-\d\d)", flat):
            out["dates"] = sorted({m[1], m[2]})
    elif "铁路电子客票" in flat:
        out["kind"] = "rail"
        out["refund"] = "退票费" in flat
        out["amount"] = max(amounts, default=None)
        travel = re.sub(r"开票日期[：:]\d{4}年\d\d月\d\d日", "", flat)
        if m := re.search(r"(\d{4})年(\d\d)月(\d\d)日", travel):
            out["dates"] = ["-".join(m.groups())]
        if m := re.search(r"(\d\d:\d\d)开", flat):
            out["depart"] = m[1]
        if m := re.search(r"([一-龥]+站)\s+(?:[A-Z]?\d+\s+)?([一-龥]+站)", t):
            out["from"], out["to"] = m[1], m[2]
    elif "住宿" in flat:
        out["kind"] = "hotel"
        out["amount"] = max(amounts, default=None)
    elif "客运服" in flat:
        out["kind"] = "ride"
        out["amount"] = max(amounts, default=None)
        out["dates"] = sorted(set(re.findall(r"20\d\d-\d\d-\d\d", t)))
    else:
        out["amount"] = max(amounts, default=None)
    if out["amount"] is None:
        out["warnings"].append("没有识别到金额，需要人工查看")
    if (m := re.match(r"\d{6}_([\d.]+)_", name)) and out["amount"] is not None and abs(float(m[1]) - out["amount"]) > 0.005:
        out["warnings"].append(f"文件名金额 {m[1]} 与票面 {out['amount']} 不一致")
    out["taxpayers"] = re.findall(r"(?<![A-Z\d])9[A-Z\d]{17}(?![A-Z\d])", t)
    return out


def pdf_text(data):
    import pypdfium2

    doc = pypdfium2.PdfDocument(data)
    try:
        return "\n".join(page.get_textpage().get_text_range() for page in doc)
    finally:
        doc.close()


def zip_name(info):
    if info.flag_bits & 0x800:
        return info.filename
    raw = info.filename.encode("cp437", "replace")
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass
    return info.filename


def load(paths):
    """展开目录和 zip，返回 [(文件名, 字节, 来源路径)]。zip 里的统计表忽略。"""
    files = []
    for path in map(Path, paths):
        if path.is_dir():
            files += load(sorted(p for p in path.iterdir() if p.suffix.lower() == ".pdf"))
        elif path.suffix.lower() == ".zip":
            with zipfile.ZipFile(ensure_local(path)) as z:
                files += [(Path(zip_name(i)).name, z.read(i), path) for i in z.infolist() if zip_name(i).lower().endswith(".pdf")]
        else:
            files.append((path.name, ensure_local(path).read_bytes(), path))
    return files


def read(paths, tax_id=None):
    items = []
    for name, data, source in load(paths):
        item = parse(pdf_text(io.BytesIO(data)), name)
        item["source"] = os.fspath(source)
        if tax_id and item["kind"] != "ride_sheet" and tax_id not in item["taxpayers"]:
            item["warnings"].append("发票抬头税号不是公司税号")
        del item["taxpayers"]
        items.append(item)
    seen = {}
    for item in items:
        if item["kind"] != "ride_sheet" and item["number"]:
            if item["number"] in seen:
                item["warnings"].append(f"与 {seen[item['number']]} 是同一张发票")
            seen.setdefault(item["number"], item["file"])
    sheets = [i["amount"] for i in items if i["kind"] == "ride_sheet"]
    for item in items:
        if item["kind"] == "ride":
            if item["amount"] in sheets:
                sheets.remove(item["amount"])
            else:
                item["warnings"].append("缺少金额相同的行程单")
    return items


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("用法：uv run invoices.py <pdf|zip|目录>...")
    print(json.dumps(read(sys.argv[1:]), ensure_ascii=False, indent=1))
