# 字体渲染改善（2.10）

720P / 1080P 小屏的后续改进、HarmonyOS Sans 字体与当前验证方法见 [2.11 低分辨率字体说明](low-resolution-fonts-2.11.md)。

## 改动范围

目标是改善文字轮廓的柔和度、笔画一致性和中英文混排。此改动覆盖容器桌面与浏览器控制界面两层；视频里已经绘制好的字形无法通过网页 `font-family` 重新排版。

| 层级 | 原有问题 | 2.10 行为 |
| --- | --- | --- |
| 桌面字体 | 缺少统一的字体回退与渲染策略 | 安装 Noto Latin、CJK 和彩色表情字体；通用无衬线、衬线与等宽字体有明确回退 |
| 字形栅格化 | DPI 更新强制 `hintfull` 与 RGB 子像素抗锯齿 | Fontconfig、Xresources 和 Xsettings 统一使用抗锯齿、`hintslight` 与 `rgba=none` |
| 小字号字形 | 字体可能选择嵌入的低分辨率位图 | 非彩色轮廓字体禁用 embedded bitmap；彩色表情保持位图支持 |
| 桌面状态 | 原实现重写整个 `.Xresources` / `.xsettingsd` | 只更新受管理的字体键，合并 X resources，保留其他主题、光标与应用设置 |
| 启动与重连 | 字体修改可能被下一次缩放覆盖 | 启动桌面应用前应用同一策略；后续 DPI 更新调用同一实现 |
| 浏览器界面 | 字体族不一致，部分 10–13px 标签使用 800 字重 | 共用系统字体栈、控件字体继承、字号配套行高与更适当的字重 |
| 空闲模式 | `image-rendering:optimizeSpeed` 覆盖画布采样 | 移除此覆盖，继续使用原有画布抗锯齿选项 |

中文默认使用 Noto Sans CJK SC；有日文语言标记时仍由 Noto CJK 的发行版规则选择 JP 字形。微软雅黑、微软雅黑 UI 与苹方 SC 缺失时提供 Noto Sans CJK SC 回退，已安装且被显式指定的字体仍可匹配。

浏览器使用客户端本地字体：Apple 系统字体、Segoe UI Variable / Segoe UI、中文系统字体与 Noto 等回退。`-webkit-font-smoothing` / `-moz-osx-font-smoothing` 仅作为支持这些属性的平台提示，不将它们描述为 Windows 光栅化开关。

## 选择依据与边界

- 远程桌面会出现在不同像素排列、缩放比例和方向的显示器上。灰度抗锯齿不依赖固定 RGB 子像素顺序，因此作为串流默认策略。
- 轻度 Hinting 是 96 DPI 小字清晰度与字形柔和度之间的折中；不直接把整个界面放大到 200%，也不强制更改浏览器缩放。
- 图像经过视频采集与客户端显示后，仍受实际分辨率、缩放和显示设备影响。本次没有更改编码器、码率、CRF、默认 96 DPI 或用户已保存的缩放比例。
- 没有使用文字描边、额外文字阴影、模糊滤镜或视频后处理来伪造字体。没有打包 Apple 字体。
- 目标是接近 macOS 的柔和、均匀观感；Linux FreeType、应用私有渲染器和 macOS Core Text 不同，不能声称逐像素等同。应用自己指定的字体或私有绘制路径仍可能覆盖系统偏好。

## 部署

这是源码与镜像构建配置更新。需要重新构建镜像、按原有配置重建容器，随后重新加载浏览器；只刷新页面不能升级容器字体。字体安装放在最终 `runtime` 构建阶段，复用已有 `RUNTIME_BASE` 时也会生效。

在现有部署目录使用现有 Compose 配置：

```bash
docker compose build wechat-selkies
docker compose up -d --no-deps wechat-selkies
```

已启动的微信 / QQ 需要随容器重建重新启动，使其重新读取字体配置。`/config` 内已有 DPI、主题与光标设置保留；无需删除配置目录。

## 验证

源码回归：

```bash
python3 -m unittest discover -s tests -p 'test_desktop_fonts.py' -v
node tests/test_toolbox_layout.js
node tests/test_sidebar_scroll_render.js
node tests/test_dock_download_ui.js
node tests/test_dock_network_monitor.js
node tests/test_video_preferences_client.js
```

字体测试覆盖启动时保留 DPI、96 / 120 / 192 DPI 往返、主题与光标配置保留、重复键清理、符号链接与权限保留、幂等写入、`xrdb -merge`、按桌面用户重载 Xsettings，以及实际 Fontconfig 的英文 / 中文 / 日文 / 彩色表情匹配。Fontconfig 集成测试需要字体包；CI 会安装这些依赖。

在重建后的容器检查实际匹配：

```bash
docker exec -u abc wechat-selkies fc-match -f '%{family} | hint=%{hintstyle} | rgba=%{rgba} | bitmap=%{embeddedbitmap}\n' 'sans-serif:lang=zh-cn:charset=4e2d'
docker exec -u abc wechat-selkies fc-match -f '%{family} | hint=%{hintstyle} | rgba=%{rgba}\n' 'sans-serif:lang=en'
docker exec -u abc wechat-selkies fc-match -f '%{family} | bitmap=%{embeddedbitmap} | color=%{color}\n' 'Noto Color Emoji'
docker exec -u abc wechat-selkies cat /config/.xsettingsd
```

文本预期为 `hint=1`（slight）、`rgba=5`（none）；非彩色轮廓字形 `bitmap=False`。彩色表情不应被禁用位图。Xsettings 应包含 `Xft/HintStyle "hintslight"` 与 `Xft/RGBA "none"`，DPI 应与原显示设置一致。

最终观感应在同一设备、相同分辨率、相同显示比例下比较微信 / QQ 的正文、输入框、菜单和通知。当前优先检查 1280 × 720 与 1920 × 1080，随后检查分数 DPR 与窄窗口；详见 2.11 的验收矩阵。此轮完成源码、实际字体匹配及既有交互回归；执行环境没有 Docker 和可用的本地浏览器二进制，未完成真实微信 / QQ 界面截图或 macOS 并排像素验收。

## 参考

- [Fontconfig 配置与属性定义](https://fontconfig.pages.freedesktop.org/fontconfig/fontconfig-user.html)：字体匹配、别名、`hintstyle`、`rgba`、`embeddedbitmap`、`color`。
- [FreeType 对轻度 Hinting 与文字渲染的说明](https://freetype.org/freetype2/docs/hinting/text-rendering-general.html)：像素对齐、字形保真与笔画增重的取舍。
- [Qt 高 DPI 文档](https://doc.qt.io/qt-6/highdpi.html)：X11 上 Xsettings / Xresources 的 DPI 优先级与实际像素密度。
- [LinuxServer Selkies 桌面启动服务](https://github.com/linuxserver/docker-baseimage-selkies/blob/ubuntunoble/root/etc/s6-overlay/s6-rc.d/svc-de/run)：Xresources 与桌面启动顺序。
- [LinuxServer Xsettings 服务](https://github.com/linuxserver/docker-baseimage-selkies/blob/ubuntunoble/root/etc/s6-overlay/s6-rc.d/svc-xsettingsd/run)：已有配置与 Xsettings 进程。
