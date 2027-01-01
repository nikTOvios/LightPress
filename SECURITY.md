# Security Policy

## Supported Versions
| Version | Supported |
|---|---|
| 1.9.x | Yes |
| 1.8.x | Yes |
| 1.6.x and earlier | No |

## Reporting a Vulnerability
优先通过 GitHub Security Advisories 私下报告：https://github.com/nikTOvios/LightPress/security/advisories/new
非敏感问题可用 Issues：https://github.com/nikTOvios/LightPress/issues
不要在公开页面发布可利用代码、真实用户数据或密码。

## Security Architecture
- PBKDF2-HMAC-SHA256（600,000 轮）+ AES-256-CTR + 逐块 HMAC-SHA256
- Windows BCryptGenRandom，POSIX /dev/urandom
- 密码不写入命令行、配置文件或日志
- 解压拦截绝对路径、.. 穿越、符号链接、重解析点
- 临时文件写入 + 原子替换
- 7z 暂不支持加密压缩
