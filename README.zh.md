# AWG Router Extended

[English](README.md) · [Русский](README.ru.md) · 中文 · [فارسی](README.fa.md)

AWG Router Extended 是面向多个管理组的自托管 AmneziaWG 面板，由 [ipanagushin](https://github.com/ipanagushin) 维护，基于 [r-slashslash 的 AWG Router 1.24.0](https://github.com/r-slashslash/AWG-Router/releases/tag/v1.24.0)。

- 系统管理员管理整套部署和共享出口池。组管理员管理本组的客户端和出口。
- 客户端优先使用本组的可用出口，可按策略使用共享池。面板提供流量统计、速率峰值和负载均衡日志。
- 组管理员可以管理获授权的出口，并在「安全」中验证当前密码后更改自己的密码。
- Telegram 支持编辑、改期、取消和复制群发消息。系统管理员和组管理员可以查看出口质量和最近一小时的检查记录。🔵 表示出口或节点负载较高。TLS 正常时，连续两次检查均未收到任何 UDP 目标的回复会显示 🟡，出口仍然可用。通过 `/top` 查看本组月流量排名，系统管理员还可获取前八名的分享图片。
- 客户端列表默认按名称排序，也可按活动、出口或月流量排序。手机界面提供排序菜单和底部导航。面板支持中文、英语、俄语和波斯语。

![组概览](docs/screenshots/overview.png)

首个 Extended 正式版发布后，可在 Ubuntu 或 Debian 上安装。

```bash
curl -fsSL https://raw.githubusercontent.com/ipanagushin/AWG-Router-extended/main/install.sh -o install.sh
sudo bash install.sh
```

要安装指定版本，请在发布页面选择标签，例如 `v2.4.0`。[按标签安装](README.md#install-a-specific-release) · [2.4.0 发布说明（英语）](release-notes/v2.4.0.md#en)

本地体验可运行 `python3 -m app.demo --port 8080`，然后打开 [演示](http://127.0.0.1:8080/)。系统管理员账号为 `admin` / `demo`。以 `demo-admin` / `demo-admin` 登录可查看获授权的 Amsterdam 出口，其所有者账号为 `demo-partner` / `demo-partner`。演示数据存放在 `demo/showcase/`，VPN 操作以模拟方式执行。

完整的安装、升级和维护说明以[英语](README.md)和[俄语](README.ru.md)为主。另见[发行版](https://github.com/ipanagushin/AWG-Router-extended/releases)、[更新日志](CHANGELOG.md)和 [MIT 许可证](LICENSE)。
