---
trigger: always_on
---
# 代码规范

## 类型声明

所有函数签名和变量定义必须包含严格的类型注解：

- 函数参数和返回值必须有类型声明（包括 `None`）
- 类属性必须有类型声明
- 重要变量（模块级、公共接口）必须有类型声明

```python
# ✅ 正确
def retrieve(query: str, top_k: int = 5) -> list[Document]:
    ...

timeout: float = 30.0

# ❌ 错误
def retrieve(query, top_k=5):
    ...

timeout = 30.0
```

## 函数文档字符串

每个函数/方法必须包含 docstring，说明参数功能和函数用途：

```python
def chunk_document(text: str, *, size: int = 512, overlap: int = 64) -> list[str]:
    """将长文本切分为固定大小的片段。

    Args:
        text: 待切分的原始文本内容。
        size: 每个片段的最大 token 数，默认 512。
        overlap: 相邻片段间的重叠 token 数，默认 64。

    Returns:
        切分后的文本片段列表。
    """
    ...
```

- 私有辅助函数（以 `_` 开头）至少需要一行摘要描述
- `__init__` 方法可省略 docstring，但参数含义不直观时必须补充
