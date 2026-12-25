# 钉钉报销 Skill

让 Claude Code、Codex 等支持 Agent Skills 的工具，帮你完成钉钉 OA 里的公司报销：核对哪些行程没报、从 QQ 邮箱下载发票、填写《差旅报销明细》、归档材料、填写审批单。每张审批单提交前都会停下来等你确认。

## 安装

```sh
npx -y skills add U4F5Va6c/dingtalk-expense-skill -g -a claude-code codex -y
```

需要 [uv](https://docs.astral.sh/uv/)。首次使用时，Agent 会带你创建本机配置 `~/.config/dingtalk-expense/config.json`。姓名、部门、公司税号和目录路径只保存在这个文件里。

## 使用

> 看看我还有哪些出差没报销，把发票整理好。

> 报销 10 月底那次出差。

在 Claude Code 里也可以用 `/dingtalk-expense` 调用，在 Codex 里用 `$dingtalk-expense`。

## 适用范围

| 能力 | macOS | Windows / Linux |
|---|---|---|
| 识别发票、计算金额和补助、填写明细、归档 | 支持 | 支持 |
| 把明细转成图片 | 支持，需要 Chrome、Edge、Chromium 或 Brave | 自己从 Excel 或 WPS 导出 |
| 填写钉钉审批 | 支持，需要“辅助功能”权限 | Agent 给出内容，自己填写 |
| 读取 iCost 待报销账目 | 支持 | 不支持 |

目录结构、明细模板和表单字段来自一家公司的实际流程。你的公司不同时，请 fork 后修改 [`references/`](skills/dingtalk-expense/references) 和脚本。

发票需要你先在滴滴、12306、酒店等 App 里开好，并发送到 QQ 邮箱。

## 隐私

脚本在本机读取发票、账目和审批页。Agent 读到的内容会发送给你使用的模型服务，用于公司数据前，请先确认公司允许。

MIT License。与钉钉、腾讯、iCost 无官方关系。
