# LightPress 更新日志

## [1.9.0] — 2027-01-01
ZBW5 八路交替逆 BWT、SA-IS 分桶捷径、文本/二进制/对齐记录三路径上下文混合模型。
Windows 改用 PyInstaller OneDir（版本信息 1.9.0、关闭 UPX）；macOS（ARM64/Intel）与 Linux 更新至 1.9.0，三端私有格式与加密归档互通。
五套基准 L5：Canterbury 6.7094x、Calgary 4.4182x、enwik8 4.2001x、enwik9 4.8141x、Silesia 5.0862x。
兼容：新增 --v18（兼容 1.8）与「兼容 1.6 至 1.8 版 ZPG」开关（--v16），两者互斥。
右键菜单：新增 Windows 11 一级资源管理器右键菜单（LightPress 子菜单：解压到此处、智能解压到此处、解压到 <名称>\、解压到其他文件夹...、用 LightPress 打开），支持多选、加密包与同名冲突策略；采用松散稀疏 MSIX + 原生 IContextMenu 扩展，无需管理员权限、不安装根证书，未开启开发者模式时自动回退经典菜单。设置页「右键菜单集成」开关可一键启用或卸载。

## [1.8.0] — 2026-12-31
Windows / macOS / Linux 三平台正式版，私有格式三平台互通，Windows 保留 DirectCompute GPU。
五套基准 L5：Canterbury 6.4452x、Calgary 4.3590x、enwik8 4.1943x、enwik9 4.8003x、Silesia 5.0682x。
兼容：--v16 兼容开关、.zp 兼容格式。安全：PBKDF2-HMAC-SHA256 600,000 轮 + AES-256-CTR + 逐块 HMAC-SHA256。

## [1.6.1] — 2026-12-30
Windows x64 正式版，内部版本号 1.6.0。新界面、托盘、.zpg/.zp/.pak、ZIP/7z。Silesia L5 4.8019x。

## [1.6.0] — 2026-12-18
zfuse 历史版，双语界面，ZPK3/PAK2 加密容器。

## [1.3.0] — 2026-12-12
zfuse 历史版，Windows 64 位程序包。
