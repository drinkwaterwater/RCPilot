---
trigger: always_on
---

# 依赖管理规范

## 镜像源

安装任何 Python 第三方库时，必须使用阿里云 PyPI 镜像源加速下载：

```bash
pip install <包名> -i https://mirrors.aliyun.com/pypi/simple
```

## 依赖清单同步

- 新增的 Python 依赖库必须同步补充到 `requirements.txt` 文件中，保持依赖清单与实际代码一致
