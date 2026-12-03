# 灵渠图片模型快照

来源：[灵渠模型广场](https://tokenhub.wetok.ai/pricing) → 「图像」→ 各模型详情「API」。核对日期：2026-12-03。

当日共 8 个图片模型，详情页均列出 `image-generation` 和 `image-edit`。这是平台公布的能力，实际可调用范围受令牌授权和分组限制。

| 模型 ID | 计费方式 |
| --- | --- |
| `doubao-seedream-5-0-pro` | 按张 |
| `doubao-seedream-5-5` | 按张 |
| `gpt-image-2` | 按图片和文字 token |
| `gpt-image-2.5-flare` | 按图片和文字 token |
| `gpt-image-2.5-sunburst` | 按图片和文字 token |
| `gpt-image-2.6-flare-c` | 按张 |
| `gpt-image-2.6-sunburst-c` | 按张 |
| `linqu-image` | 按张 |

这份快照用于识别图像模型，实际可见性以电脑当天按令牌调用官方 /v1/models 后保存的列表为准。模型广场有更新时，核对「图像」分类完整目录（包括分页），并用 list_models.py 的 --image-model 传入新目录。价格随分组和参数变化；查询模型不提交生图请求。
