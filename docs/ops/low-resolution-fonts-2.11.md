# 720P / 1080P 小字号字体改进（2.11）

本轮优先处理 1280 × 720、1920 × 1080 小屏上的可读性：从字形、实际显示像素、字号和文字对比度四处改善。沿用 2.10 的灰度抗锯齿与 slight hinting。

## 字体选择：HarmonyOS Sans SC

容器安装 Huawei 官方包内的 **HarmonyOS Sans SC Version 1.0**，保留 Regular 400、Medium 500、Bold 700 三个原始静态字体文件。三份字体合计 24,647,436 字节，约 24.65 MB；这是镜像内字体文件的未压缩大小，不是浏览器首次连接的下载量。

对比使用真实 Pango / Cairo / FreeType，在相同灰度抗锯齿、slight hinting、整数位置和 12 / 13 / 14 / 16 实际像素字号下绘制。检查了最终选中的字体路径及变量轴，样本文字没有缺字。以下是源端字体样本，不是微信 / QQ 截图，也没有经过串流编码。

| 字体 | 此次样本 | 本次观察与决定 |
| --- | --- | --- |
| HarmonyOS Sans SC | Version 1.0，Regular 400 / Medium 500 | 中文复杂字与拉丁混排较均衡，常用字重映射直接；选为容器默认简体中文无衬线字体 |
| MiSans | Version 4.009，静态 Regular 330；VF 轴 150–700、默认 330 | Regular 本身也适合小字；VF 400 / 500 更浓，12–13px 复杂字更容易显得密集。选用时需要独立确定字重，不能照搬其他字体的数字 |
| Noto Sans CJK SC | Regular 400 | 保持为可靠后备，并保留其他语言的 CJK 地区字形与彩色表情 |

这是当前样本下的视觉与工程判断，不是对三套字体的普遍质量排名。各家的数字字重不表示相同视觉浓度。

### 各字体的 Regular

Noto 400、MiSans Regular 330、HarmonyOS Regular 400。请以原图 100% 尺寸查看；网页预览缩图会再次重采样。

![实际 Regular 字体对比](../images/fonts-regular-2.11.png)

<details>
<summary>相同数字字重 400 / 500 的补充对比</summary>

![数字字重 400 对比](../images/fonts-weight-400-2.11.png)

500 样本中左列仍为 Noto 400，作为固定基准；中列为 MiSans VF 500，右列为 HarmonyOS Medium 500。

![数字字重 500 对比](../images/fonts-weight-500-2.11.png)

</details>

来源 URL、版本、文件大小和 SHA256 记录在 [样本元数据](font-specimens-2.11.json)。未分发 MiSans 字体文件。

## 实际行为

| 层级 | 2.11 改动 | 对低分辨率的作用 |
| --- | --- | --- |
| 容器字体 | 简体中文通用 sans-serif 优先 HarmonyOS Sans SC，Noto 保底 | 让应用通过系统字体匹配得到统一的原始轮廓字形 |
| 多语言 | 保留日文、繁体中文、韩文等地区字形；显式指定的已安装字体仍可使用 | 避免把所有 CJK 文本都强制替换成简体字形 |
| 字形栅格化 | 灰度抗锯齿、slight hinting，非彩色轮廓字体禁用内嵌位图 | 继续保持均匀笔画，彩色表情不受影响 |
| 画布采样 | 对照画布 backing pixels 与实际 CSS 尺寸 × DPR 决定采样模式 | 抗锯齿开启时，非 1∶1 显示采用浏览器正常采样；不再从显示模式猜测 1∶1 |
| 画面位置 | 有空间时将显示原点对齐物理像素，移动不超过半个物理像素 | 减少居中到半像素后产生的额外插值；不改动视频分辨率 |
| 输入覆盖层 | 与画布一起使用相同位置和尺寸，刷新输入几何 | 保持点击、拖动与输入法位置对应 |
| 浏览器文案 | 控制、通知正文、链接与操作文案主要为 13px；辅助文字至少 12px | 提供更多真实笔画像素，避免原先 9–11px 的拥挤小字 |
| 文字底板 | 文本浮层提高背景不透明度、浅化次要文字、移除小字模糊阴影 | 明亮远程窗口下仍有较稳定的文字对比度 |
| 窄窗口 | Dock 高度 38px，极窄窗口让统计信息换行；长链接浮层允许滚动 | 保留字号并容纳内容，避免依靠缩小文字挤进界面 |

抗锯齿显式关闭时仍保留像素化显示偏好。画布逻辑只在已有的尺寸/设置更新路径测量，没有新增逐帧处理。

Fontconfig 只影响采用系统字体匹配的应用；应用自带字体、强制指定的已安装字体或私有渲染器仍可能保留自己的结果。浏览器控制界面继续使用客户端本地系统字体栈；容器字体不会自动变成客户端 Web Font。

## 为什么仍保留 slight hinting

另行对实际采用的 HarmonyOS Sans SC Regular 比较了 12 / 13 / 14 / 16px 的 slight 与 full。两者在所有这些字号的中文笔画边缘与灰阶覆盖上都有变化；所测文本的整体墨迹边界相同。本轮样本没有显示 full 在各字号上持续占优，因此继续采用 slight，保留较自然、均匀的字形观感。这是样本观察，不是所有应用和屏幕下的最优结论。

![HarmonyOS Sans SC 的 slight 与 full 实际对比](../images/fonts-harmony-hinting-2.11.png)

早先 Noto CJK 11–16px 样本中 slight / full 的中文输出相同，只是那份字体的结果，不能套用到 HarmonyOS。灰度抗锯齿不依赖显示器的 RGB 子像素排列，适合作为经过采集、编码和缩放的远程桌面默认值。

720P / 1080P 表示画面像素数，不单独决定显示器 PPI。验收应同时看文字实际占用的像素数、DPR 和画面缩放。保留已有 DPI、显示比例及编码设置；没有引入超采样、锐化、描边或强制全局放大。Linux 与 macOS 的字体、光栅化和实际屏幕条件不同，不能保证逐像素达到 Retina Mac 的观感。

## 字体来源与分发

构建脚本 [install_harmony_fonts.py](../../scripts/install_harmony_fonts.py) 在最终 runtime 阶段安装字体，普通构建与复用 `RUNTIME_BASE` 都会执行。下载官方 ZIP 后，先验证归档与四个目标文件的 SHA256，再安装原始 Regular、Medium、Bold 和许可证。上游内容改变、空响应、丢失许可证或校验失败会终止构建。

- 官方包：<https://developer.huawei.com/images/download/general/HarmonyOS-Sans.zip>
- 归档 SHA256：`fb02c86e358cd9aad8d4dfa957ee502381e7ee2e94499a9133add4324b6ce69a`
- 字体目录：`/usr/local/share/fonts/harmonyos-sans-sc`
- 原始许可：`/usr/share/doc/harmonyos-sans/LICENSE.txt`

只保留安装后的字体与原始许可，不在镜像层中保留下载 ZIP，不在应用启动或页面连接时下载。浏览器“妙妙小工具”底部提供 HarmonyOS Sans 使用声明及完整许可页面。字体以其独立许可随本软件分发，字体文件没有修改、裁剪或转换格式。

当前锁定的是实际获取并校验的 Version 1.0 静态字体包；不将它描述为华为最新设计指南中的可变字体版本。

## 部署与验收

在现有部署目录更新 AXiVer 源码，使用现有 Compose 配置构建并重建容器：

```bash
docker compose build wechat-selkies
docker compose up -d --no-deps wechat-selkies
```

重新加载浏览器以取得新的画布逻辑与样式。微信 / QQ 需要随容器重新启动读取字体，无需清空 `/config`。源码版本与示例镜像标签为 2.11；提交源码不代表预构建镜像已经发布。

在容器中查看实际选择：

```bash
docker exec -u abc wechat-selkies fc-match -f '%{family} | %{style} | hint=%{hintstyle} | rgba=%{rgba}\n' 'sans-serif:lang=zh-cn:charset=4e2d'
docker exec -u abc wechat-selkies fc-match -f '%{family} | %{style}\n' 'sans-serif:lang=zh-cn:weight=100'
docker exec -u abc wechat-selkies fc-match -f '%{family}\n' 'sans-serif:lang=ja:charset=65e5'
docker exec -u abc wechat-selkies fc-match -f '%{family} | bitmap=%{embeddedbitmap} | color=%{color}\n' 'Noto Color Emoji'
```

简体中文预期为 `HarmonyOS Sans SC`，默认 Regular；Fontconfig 的 `weight=100` 表示 Medium（它不是 CSS 的 100 字重）。`hint=1` 为 slight，`rgba=5` 为 none。日文应为 Noto Sans CJK JP；彩色表情仍可使用位图。

| 验收场景 | 重点 |
| --- | --- |
| 1280 × 720，DPR 1 | 聊天正文、输入框、菜单和底部统计；清晰度与可用空间 |
| 1920 × 1080，DPR 1 | 同样本与同显示比例下比较笔画、字腔和浅色文字 |
| DPR 1.25 / 1.5 | 偶数编码尺寸与 CSS 尺寸不完全对应时，抗锯齿仍正确 |
| 奇数可用宽高、侧栏或适配窗口 | 避免半物理像素居中；点击与画面一致 |
| 360 CSS 像素及更窄窗口 | Dock 换行、文字可读、长链接操作可滚动到达 |
| 重连与 DPI 修改 | 字体策略不被重置，已有 DPI、主题、光标设置保留 |

已进行实际字体安装/匹配、真实字形样本、画布与输入几何回归，以及相关控制区交互回归。当前执行环境没有 Docker 和可用的本地浏览器二进制，未完成完整镜像构建、登录后的微信 / QQ 串流截图或 Mac 并排验收。上表是部署后的实际视觉验收范围。

## 参考

- [HarmonyOS Sans 官方介绍](https://developer.huawei.com/consumer/cn/doc/design-guides/font-0000001828772001/)
- [HarmonyOS Sans Fonts License Agreement](https://github.com/openharmony/global_system_resources/blob/master/LICENSE_Fonts)
- [MiSans 官方 FAQ](https://hyperos.mi.com/font/zh/faq/)
- [Fontconfig 配置与匹配规则](https://fontconfig.pages.freedesktop.org/fontconfig/fontconfig-user.html)
- [FreeType 文字渲染与 hinting](https://freetype.org/freetype2/docs/hinting/text-rendering-general.html)
- [Qt 高 DPI 与实际像素关系](https://doc.qt.io/qt-6/highdpi.html)
