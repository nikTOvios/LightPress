LightPress（轻压） {{VERSION}} · Windows 64 位
原生高效格式 .zpg / .zp、仅打包 .pak，同时支持 ZIP 与 7z 压缩解压。

本包内容
────────────────────────────────────────
LightPress.exe     图形界面（双击运行；支持简体中文与 English）
zfuse-core.exe     原生压缩 / 解压引擎（接口文件名保持兼容；.zpg / .zp）
zfuse-pack.exe     原生仅打包 / 解包引擎（接口文件名保持兼容；.pak）
lightpress_gui.py  图形界面 Python 源码（可选，需 Python 3 + tkinter）
assets/            界面图标与背景资源
LICENSE            MIT 许可证

命令行（原生引擎接口）
────────────────────────────────────────
zfuse-core.exe c <文件夹或文件> <输出.zpg 或 .zp> [线程数] [档位 1-5] [-e] [-y] [--json]
zfuse-core.exe d <归档> <输出目录> [线程数] [-y] [--json]
zfuse-core.exe probe|test|list <归档>
zfuse-core.exe --gpu-info          查看加速能力状态
zfuse-pack.exe c|d|probe|test|list ...

图形界面要点
────────────────────────────────────────
· 支持原生增强格式（.zpg，ZPG1 外层）、兼容格式（.zp）、仅打包（.pak）以及标准 ZIP / 7z。
· 设置保存在 %APPDATA%\LightPress\settings.json，历史记录保存在同目录 history.json；
  首次启动时会从旧版配置目录无损迁移已有设置（不覆盖已有新配置）。
· 点击窗口最小化按钮会将程序隐藏到系统托盘（不在桌面右下角留下悬浮条）：
  左键单击托盘图标恢复窗口，右键托盘菜单可选择“显示窗口”或“退出”。
· 密码只通过子进程环境变量 ZFUSE_PASS 或加密管道传给引擎，不写入命令行、设置文件或日志。
· 事务保护：压缩与 ZIP 处理先写同目录临时文件（.lightpress-tmp-* 后缀），全部写完并校验后再替换目标；
  失败或取消只清理本次临时文件，已有目标保持原样。

自检
────────────────────────────────────────
运行 LightPress.exe --selftest 可进行无窗口自检（通过时输出 SELFTEST OK，退出码为 0）。

注意
────────────────────────────────────────
· 增强格式（.zpg / ZPG1）请使用本版解压；如需交给旧版用户使用，请选择“兼容”模式（.zp）。
· 加密归档忘记密码无法恢复；解压不依赖显卡。
