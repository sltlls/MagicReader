# Toy Attention 阅读笔记

> [!TIP] 这是一份演示笔记
> 与左侧的演示 PDF 一起由 `scripts/make_demo.py` 生成，用来体验笔记渲染、批注、截图摘录与 AI 辅读。

## 一句话总结

**Toy Attention** 用一个极简的编码器–解码器结构演示了缩放点积注意力（Scaled Dot-Product Attention）的计算流程，并在合成序列任务上给出了玩具规模的对比实验。

## 核心贡献

1. 提出可复现的玩具版注意力实现（第 2 页）。
2. 给出合成序列任务上的消融实验（第 2 页）。
3. 开源代码与数据生成脚本用于教学（第 3 页）。

## 方法

注意力权重由查询与键的点积经过缩放和 softmax 得到：

$$
\operatorname{Attention}(Q, K, V) = \operatorname{softmax}\left(\frac{QK^\top}{\sqrt{d_k}}\right)V
$$

残差连接与层归一化写成：

$$ y = \operatorname{LayerNorm}(x + \operatorname{Attention}(x)) $$

核心伪代码：

```python
def attention(q, k, v):
    scores = q @ k.transpose(-2, -1) / math.sqrt(q.size(-1))
    weights = scores.softmax(dim=-1)
    return weights @ v
```

![演示配图：编码器-解码器示意](assets/demo-paper/demo-figure.png)

## 实验对比

| 模型 | 参数量 | 准确率 |
|---|---|---|
| LSTM baseline | 1.2M | 71.3% |
| Toy Attention | 1.1M | 78.6% |
| + 位置编码 | 1.1M | 81.2% |

- [x] 复现 baseline
- [x] 消融位置编码
- [ ] 尝试更大的隐藏维度

## 摘录与思考

> [!QUOTE] 摘录 · 第 3 页
> The main limitation is that experiments only cover synthetic sequences.

> 局限在于只验证了合成序列；真实语料上的表现仍需要进一步实验。

## 术语

- **Scaled Dot-Product Attention**：缩放点积注意力
- **Multi-Head**：多头注意力，把 Q / K / V 投影到多个子空间
