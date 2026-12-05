# AWG Router Extended

[English](README.md) · [Русский](README.ru.md) · 中文 · [فارسی](README.fa.md)

AWG Router Extended 是面向多个管理组的自托管 AmneziaWG 面板，由 [ipanagushin](https://github.com/ipanagushin) 维护，基于 [r-slashslash 的 AWG Router 1.24.0](https://github.com/r-slashslash/AWG-Router/releases/tag/v1.24.0)。

- 系统管理员管理整套部署和共享出口池。组管理员管理本组的客户端和出口。
- 客户端优先使用本组的可用出口，可按策略使用共享池。面板提供流量统计、速率峰值和负载均衡日志。
- 手机界面支持底部导航，面板提供中文、英语、俄语和波斯语。

![组概览](docs/screenshots/overview.png)

首个 Extended 正式版发布后，可在 Ubuntu 或 Debian 上安装。

```bash
curl -fsSL https://raw.githubusercontent.com/ipanagushin/AWG-Router-extended/main/install.sh -o install.sh
sudo bash install.sh
```

要安装指定版本，请在发布页面选择标签，例如 `v2.1.1`。[按标签安装](README.md#install-a-specific-release) · [2.1.1 发布说明（英语）](release-notes/v2.1.1.md#en)

本地体验可运行 `python3 -m app.demo --port 8080`，然后打开 [演示](http://127.0.0.1:8080/)。系统管理员账号为 `admin` / `demo`，组管理员账号为 `demo-admin` / `demo-admin`。

完整的安装、升级和维护说明以[英语](README.md)和[俄语](README.ru.md)为主。另见[发行版](https://github.com/ipanagushin/AWG-Router-extended/releases)、[更新日志](CHANGELOG.md)和 [MIT 许可证](LICENSE)。
