# 设备安全工况台

使用 Python 3.10 或更新版本，自带标准库即可运行。以下命令在当前目录记录合成示例。

    python3 device_care.py register a0 lab microscope
    python3 device_care.py observe a0 2026-10-03 drift 0.5
    python3 device_care.py log a0

运行 `python3 device_care.py --help` 查看本地数据文件选项。命令把查询或更新结果输出为 JSON。
