# 合成与对抗测试（非官方案例）

本目录及根目录 `test_validate_assertions.py` 中的论文、页面、表格、数值和 DOI/标识符均为**人工构造的校验夹具**，只用于证明校验器能识别错误，不代表任何真实论文结论、平台固定案例、白板或官方成绩。

覆盖：伪造主/补充片段、伪造数值、欧洲小数逗号双向错误、跨断言/补充证据的 locale 隔离、空 `basis`、空成功、无原文验真、页码越界、来源元数据缺失、内容重复、表格行列错绑、同值同名行 row_path、共享表锚、人工复核拒绝、PDF 文本层符号腐蚀、渲染图像证据与哈希、非有限 bbox/JSON 数值、PDF 哈希/页数/空页/全局与逐页物理映射、表格物理页回读、结构化句定位、显式 coverage 页码与包含/排除冲突、嵌套数组成员契约、表格候选矩阵转换。

```bash
python test_validate_assertions.py
python -m unittest discover -s tests -v
```

CLI 测试会在系统临时目录创建并清理文件；可用环境变量 `NANOPUB_TEST_TMP` 指定临时根目录。所有正式论文运行仍必须另外提供真实 `--source`，表格断言另加 `--table-index`。
