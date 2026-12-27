"""发票识别、金额计算和写表的回归测试。票面文本是按真实版式改写的虚构数据。"""
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "dingtalk-expense" / "scripts"))
import dingtalk  # noqa: E402
import expense  # noqa: E402
import icost  # noqa: E402
import invoices  # noqa: E402

NO = "12345678901234567890"
TEXTS = {
    "车次在两站之间": (f"发票号码:{NO}\n开票日期:2026年02月10日\n甲城站 G101 乙城站\n2026年02月03日 13:20开 02车03A号\n票价:\n电子发票（铁路电子客票）\n￥45.00",
                 {"kind": "rail", "amount": 45.0, "number": NO, "dates": ["2026-02-03"], "depart": "13:20", "from": "甲城站", "to": "乙城站", "refund": False}),
    "站名在文末": (f"发票号码:{NO}\nD202\n2026年02月04日\n电子发票（铁路电子客票）\n09:30开 02车03B号\n票价:￥120.00\n开票日期:2026年02月10日\n甲城南站 乙城站",
              {"kind": "rail", "amount": 120.0, "dates": ["2026-02-04"], "depart": "09:30", "from": "甲城南站", "to": "乙城站"}),
    "退票费": (f"发票号码:{NO}\n2026年02月05日 15:10开\n退票费:\n电子发票（铁路电子客票）\n￥7.50", {"kind": "rail", "amount": 7.5, "refund": True}),
    "打车含折扣行": (f"发票号码 : {NO}\n开票日期 : 2026年02月10日\n*交通运输服务*客运服 25.00\n务费\n合 计 ¥20.39 ¥0.61\n张三 2026-02-06 甲地 乙地 出租车\n（小 写）¥21.00",
               {"kind": "ride", "amount": 21.0, "dates": ["2026-02-06"]}),
    "行程单": ("滴滴出行-行程单\nDIDI TRAVEL - TRIP TABLE\n行程起止日期：2026-02-06 至 2026-02-07\n共2笔行程， 合计33.30元", {"kind": "ride_sheet", "amount": 33.3, "dates": ["2026-02-06", "2026-02-07"]}),
    "住宿备注含20位银行账号": (f"发票号码：\n开票日期：\n{NO}\n*生产生活服务*住宿费\n¥188.68 ¥11.32\n¥200.00\n银行账号:99999999999999999999", {"kind": "hotel", "amount": 200.0, "number": NO, "warnings": []}),
}


class InvoiceTests(unittest.TestCase):
    def test_parse(self):
        for name, (text, expected) in TEXTS.items():
            with self.subTest(name):
                got = invoices.parse(text)
                self.assertEqual({k: got.get(k) for k in expected}, expected)

    def test_parse_warns_when_total_would_be_wrong(self):
        two = invoices.parse(f"发票号码: {NO}\n客运服务费 ¥5.00\n发票号码: {NO[::-1]}\n¥6.00")
        self.assertIn("2 张发票", two["warnings"][0])
        renamed = invoices.parse("住宿费 ¥20.00", "260101_10.00_某酒店.pdf")
        self.assertIn("不一致", renamed["warnings"][0])


class ExpenseTests(unittest.TestCase):
    def test_allowance_days(self):
        def train(day, depart, refund=False):
            return {"kind": "rail", "dates": [day], "depart": depart, "refund": refund}

        for name, items, days in (
            ("上午出发", [train("2026-02-03", "10:00"), train("2026-02-03", "12:30")], 2),
            ("中午后出发", [train("2026-02-03", "13:20")], 1.5),
            ("只有返程在下午", [train("2026-02-04", "18:00")], 2),
            ("下午的票已退", [train("2026-02-03", "15:10", True)], 2),
        ):
            with self.subTest(name):
                self.assertEqual(expense.allowance_days("2026-02-03", "2026-02-04", items), days)

    def test_upper_matches_template_formula(self):
        for value, text in (("1045.50", "壹仟零肆拾伍圆伍角整"), ("2306.07", "贰仟叁佰零陆圆零柒分"), ("100.05", "壹佰圆零伍分"), ("10001.10", "壹万零壹圆壹角整"), ("0.05", "伍分")):
            with self.subTest(value):
                self.assertEqual(expense.upper(value), "人民币" + text)

    def test_write_sheet_keeps_formulas_and_caches_results(self):
        cells = "".join(f'<c r="{c}7" s="1"/>' for c in "BCDEIJNO") + '<c r="P7" s="2"/><c r="G14"/>'
        cells += "".join(f'<c r="{r}"><f>{f}</f><v>0</v></c>' for r, f in (("I14", "G14*50"), ("F15", "I14+SUM(P7:P13)"), ("F16", "UP(F15)"), ("P15", "J7/1.09*0.09")))
        with tempfile.TemporaryDirectory() as tmp:
            template, target = Path(tmp) / "t.xlsx", Path(tmp) / "out" / "o.xlsx"
            with zipfile.ZipFile(template, "w") as z:
                z.writestr("xl/worksheets/sheet1.xml", cells)
                z.writestr("xl/calcChain.xml", "")
                z.writestr("[Content_Types].xml", '<a/><Override PartName="/xl/calcChain.xml"/>')
                z.writestr("xl/_rels/workbook.xml.rels", '<Relationship Id="1" Target="calcChain.xml"/>')
            row = {"start": "2026-03-10", "end": "2026-03-13", "from": "甲", "to": "乙", "rail_count": 2, "rail": 200, "ride": 45.5, "hotel": 600}
            expense.write_sheet(template, target, [row], 4)
            with zipfile.ZipFile(target) as z:
                xml = z.read("xl/worksheets/sheet1.xml").decode()
                self.assertNotIn("xl/calcChain.xml", z.namelist())
                self.assertNotIn(b"calcChain", z.read("[Content_Types].xml") + z.read("xl/_rels/workbook.xml.rels"))
        self.assertIn('<c r="J7" s="1"><v>200</v></c>', xml)
        self.assertIn("<f>I14+SUM(P7:P13)</f><v>1045.50</v>", xml)
        self.assertIn("<v>人民币壹仟零肆拾伍圆伍角整</v>", xml)

    def test_never_overwrites_or_loses_an_invoice(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.pdf"
            target.write_bytes(b"old")
            with self.assertRaises(SystemExit):
                expense.put(b"new", target)
            self.assertEqual(target.read_bytes(), b"old")
        plan = {"items": [{"kind": "ride", "amount": 10}, {"kind": "ride", "amount": 5}], "rows": [{"ride": 10}]}
        with self.assertRaises(SystemExit):
            expense.check_travel(plan)


class DingTalkFieldTests(unittest.TestCase):
    """节点顺序照抄钉钉的实际输出：表头整行重复出现，明细按列排列。"""

    HEAD = [("AXStaticText", t, None) for t in ("*费用明细", "费用发生日期", "*报销金额（元）", "电子发票上传", "附件", "操作")]
    ROWS = [("AXTextArea", "", "明细1"), ("AXTextField", "", "日期1"), ("AXTextField", "", "金额1"), ("AXTextArea", "", "明细2"), ("AXTextField", "", "日期2"), ("AXTextField", "", "金额2")]
    COLUMNS = [
        ("AXStaticText", "*费用明细", None), ("AXTextArea", "", "明细1"), ("AXStaticText", "写了字的明细", None), ("AXTextArea", "", "明细2"),
        ("AXStaticText", "费用发生日期", None), ("AXTextField", "", "日期1"), ("AXButton", "close-circle", None), ("AXTextField", "", "日期2"),
        ("AXStaticText", "*报销金额（元）", None), ("AXTextField", "", "金额1"), ("AXTextField", "", "金额2"),
        ("AXStaticText", "电子发票上传", None), ("AXStaticText", "添加附件", "上传1"), ("AXStaticText", "a.pdf", None), ("AXStaticText", "添加附件", "上传2"),
        ("AXStaticText", "附件", None), ("AXStaticText", "添加附件", "其他1"), ("AXStaticText", "操作", None),
    ]
    ITEMS = [("AXStaticText", "报销明细", None), *HEAD, *ROWS, *COLUMNS, *HEAD, ("AXButton", "添加", None),
             ("AXStaticText", "总报销金额（元）", None), ("AXTextField", "", "总额")]

    def test_each_label_maps_to_its_own_column(self):
        inputs = lambda r, t: r in dingtalk.INPUTS
        add = lambda r, t: t.startswith("添加")
        for name, wanted, expected in (
            ("费用明细", inputs, ["明细1", "明细2"]), ("费用发生日期", inputs, ["日期1", "日期2"]), ("报销金额（元）", inputs, ["金额1", "金额2"]),
            ("电子发票上传", add, ["上传1", "上传2"]), ("总报销金额（元）", inputs, ["总额"]),
        ):
            with self.subTest(name):
                self.assertEqual(dingtalk.match_fields(self.ITEMS, name, wanted), expected)

    def test_shown_matches_full_and_shortened_names(self):
        name = "20260102_12.00_示例公司.pdf"
        for text, expected in ((name, True), ("20260102....pdf", True), ("20260103....pdf", False), ("20260102....png", False), ("添加附件", False)):
            with self.subTest(text):
                self.assertEqual(dingtalk.shown(name, text), expected)


class DroppingDateField:
    """假的辅助功能接口：日期输入框丢弃直接写入的值，只有点日期格才生效。"""

    # 同一日期有两个格子；10 月的日历里也有 9 月的日期
    DAYS = [("AXCell", d, f"{d}#{n}") for d in ("2026-09-28", "2026-10-15") for n in (1, 2)]

    def __init__(self):
        self.value, self.opened, self.clicked = "2026-10-01", False, []

    def nodes(self):
        # 明细表里标签相同的单元格不是日期格
        form = [("AXStaticText", "费用发生日期", None), ("AXTextField", "", "输入框"), ("AXCell", "2026-10-15", "明细单元格"), ("AXButton", "保存草稿", "保存草稿")]
        return form + (self.DAYS if self.opened else [])

    def AXUIElementCopyActionNames(self, e, _):
        return 0, ["AXPress"]

    def AXUIElementPerformAction(self, e, _):
        self.opened = e == "输入框"
        if not self.opened:
            self.clicked.append(e)
            self.value = e.split("#")[0]
        return 0

    def AXUIElementSetAttributeValue(self, e, name, _):
        if name == "AXValue":
            self.value, self.opened = "", False
        return 0

    def AXUIElementCopyAttributeValue(self, e, name, _):
        return 0, self.value


class DingTalkDateTests(unittest.TestCase):
    def test_dropped_date_falls_back_to_calendar_cell(self):
        for value, clicked in (("2026-10-15", ["2026-10-15#1"]), ("2026-08-12", []), ("2026-10-15 09:30", [])):
            form = DroppingDateField()
            with self.subTest(value), mock.patch.multiple(dingtalk, ax=form, nodes=form.nodes, key=mock.Mock()), mock.patch("time.sleep"), mock.patch("builtins.print"):
                if clicked:
                    dingtalk.set_value("费用发生日期", value)
                else:
                    with self.assertRaises(SystemExit):
                        dingtalk.set_value("费用发生日期", value)
                self.assertEqual(form.clicked, clicked)


class ICostTests(unittest.TestCase):
    def test_merges_scrolled_snapshots_and_checks_totals(self):
        first = ["2026/12", "待报销: ¥40.00", "交通-打车, 12-23 · 滴滴 甲-乙, ¥20.00, 花呗", "交通-打车, 12-23 · 滴滴 甲-乙, ¥20.00, 花呗", "2026/11", "待报销: ¥1,050.00"]
        second = ["交通-打车, 12-23 · 滴滴 甲-乙, ¥20.00, 花呗", "2026/11", "待报销: ¥1,050.00", "办公, 11-15 · 租赁, ¥1,050.00, 花呗"]
        self.assertFalse(icost.parse([first])["complete"])
        merged = icost.parse([first, second])
        self.assertTrue(merged["complete"], json.dumps(merged, ensure_ascii=False))
        self.assertEqual([i["amount"] for i in merged["items"]], [1050.0, 20.0, 20.0])

    def test_same_month_of_different_years(self):
        merged = icost.parse([["2026/12", "待报销: ¥1.00", "办公, 12-02, ¥1.00", "2025/12", "待报销: ¥5.00", "办公, 12-09, ¥2.00"], ["办公, 12-09, ¥2.00", "办公, 12-03, ¥3.00"]])
        self.assertTrue(merged["complete"], json.dumps(merged, ensure_ascii=False))
        self.assertEqual([i["date"] for i in merged["items"]], ["2025-12-03", "2025-12-09", "2026-12-02"])


if __name__ == "__main__":
    unittest.main()
