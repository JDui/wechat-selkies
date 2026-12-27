# Linux 微信、QQ 随包资源离线证据

容器镜像为本机已有的 wechat-selkies:2.11-unified。命令使用 docker run --rm --network none --entrypoint /bin/sh，无宿主机目录挂载。此次仅查询安装包元数据、桌面入口和未封装的资源文件名，没有启动客户端。

| 项目 | 微信 | QQ |
| --- | --- | --- |
| dpkg 包及版本 | wechat 4.1.13.9（amd64，WeChat Team，来源字段 wechat-stable） | linuxqq 3.2.32-51802（amd64，Tencent） |
| 桌面项 | wechat.desktop，中文名称“微信”，中文说明“微信桌面版” | qq.desktop，名称 QQ |
| 可见随包资源 | 应用图标及 RadiumWMPF 运行时的 zh-CN、en-US locale 文件名，未获得会话列表文字 | PNG 资源中有 group-default-avatar、guild-avatar、contact-notify-logo、service-notify 等文件名，不能确定哪些资源会作为会话列表项，也不能由此推定分组或覆盖范围 |
| 无障碍 | wechat 包声明的常规 Depends 是 CJK 字体，不能据此判定是否提供 AT-SPI | linuxqq 包声明依赖 libatspi2.0-0，并包含 Electron 许可文件。该依赖不能证明登录后的会话视图会向 AT-SPI 公开行角色、名称或列表范围 |

两端会话列表真实标题、行类型及分组、虚拟化或分页、滚动遍历上界、未读/隐藏/折叠/服务类会话覆盖、无障碍语义和稳定会话标识，均无法用这次静态证据确认。结论为“全量暴露未验证”。

可复核命令（PowerShell）

~~~powershell
docker run --rm --network none --entrypoint /bin/sh wechat-selkies:2.11-unified -c 'dpkg-query -s wechat linuxqq'
docker run --rm --network none --entrypoint /bin/sh wechat-selkies:2.11-unified -c 'cat /usr/share/applications/wechat.desktop /usr/share/applications/qq.desktop'
docker run --rm --network none --entrypoint /bin/sh wechat-selkies:2.11-unified -c 'dpkg-query -L wechat | grep -Ei "locale|translation|accessibility|\.desktop$|\.png$|\.svg$"'
docker run --rm --network none --entrypoint /bin/sh wechat-selkies:2.11-unified -c 'ls /opt/QQ/resources/app/resource; ls /opt/QQ/LICENSE.electron.txt'
~~~
