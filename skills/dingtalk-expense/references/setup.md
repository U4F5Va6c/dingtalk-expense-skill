# 初始化

## 依赖

- [uv](https://docs.astral.sh/uv/)：运行脚本并自动安装 Python 依赖。
- macOS：钉钉客户端；Chrome、Edge、Chromium 或 Brave 之一（把明细转成图片）。
- 运行 Agent 的应用需要“辅助功能”权限：系统设置 → 隐私与安全性 → 辅助功能。由用户自己勾选。

## 配置文件

写入 `~/.config/dingtalk-expense/config.json`。先看报销目录里最近一次的文件名和钉钉历史记录，推断出各项的值，再请用户确认。

```json
{
  "root": "~/Documents/报销",
  "template": "差旅报销明细-示例.xlsx",
  "team": "产品线",
  "name": "张三",
  "origin": "上海",
  "tax_id": "公司统一社会信用代码",
  "departments": {"默认": ["一级部门", "二级部门"]}
}
```

| 字段 | 说明 |
|---|---|
| `root` | 报销目录；`交通`、`酒店`、`报销明细`、`打印`、`日常费用报销申请` 都在它下面 |
| `template` | 公司的明细模板，相对 `root`；需要是未填写费用的空模板 |
| `team`、`name` | 明细文件名的前两段：`{team}-{name}-差旅报销明细-…` |
| `origin` | 出发城市 |
| `tax_id` | 可选；填写后会检查发票抬头 |
| `departments` | 可选；项目名到钉钉部门菜单路径的对应关系，按项目选，不确定时问用户 |

## 其他系统

Windows 和 Linux 可以运行 `invoices.py` 和 `expense.py`，但不会生成图片，也不能操作钉钉和 iCost：图片由用户从 Excel 或 WPS 导出，审批由用户在钉钉里填写，Agent 提供每个字段的内容。
