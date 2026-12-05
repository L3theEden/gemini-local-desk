# Gemini Local Desk 品牌形象

用户已选择 **C · 折翼的图片方向**。最终精修资产为 [c-folded-flight-refined.png](c-folded-flight-refined.png)，工作台采用与其内容相同的 [brand.png](../../localdesk/static/brand.png)，用于顶栏、欢迎区与 favicon；原稿保留。请打开 [精修前后对比](refinement.html) 查看 16 / 24 / 32 / 64 / 256px、墨黑与校样白、实际 48px 顶栏；[初轮方向页](index.html)默认显示 C，A、B 作为存档。

## 品牌判断

保留燕作为主母题。它与已有[品牌母图](../bench-of-proof.webp)有连续性，也能表达聊天与本机之间的往返、执行结果回到原对话，以及工作落回本地的归位感。这些是视觉联想，不是对安全性或执行成功的承诺。

“本机”由 Local Desk 字标和工作区语境说清；“验真”由提案原文、逐条审批与真实退出码建立；“掌控”由权限、拒绝和回退等实际交互体现。标志不叠加永久对勾、锁、盾牌、终端符号或 AI 四角星。

旧图形的多个尖角权重接近，头、翼、尾缺少层级，容易被读成星形或飞镖。本次保留三个稳定辨识点：小而圆的头部、实体胸部连接的弧翼，以及清楚敞开的分叉尾。不增加眼睛、羽纹等会在 24px 消失的细节。

## 候选

| 候选 | 资产 | 设计与取舍 |
| --- | --- | --- |
| C · 折翼精修，已选 | [c-folded-flight-refined.png](c-folded-flight-refined.png) | 1254 × 1254 透明 PNG。保留用户选中的圆头、扬起上翼、内部翼口与分叉长尾，直接精修边缘和填充。已通过真实 Chrome 深浅背景与常用尺寸的合成检查。 |
| C · 折翼原稿 | [c-folded-flight.png](c-folded-flight.png) | 初次生成的 PNG，保留为前后对照。 |
| A · 归燕，存档 | [a-swept-swallow.svg](a-swept-swallow.svg) | 手绘单路径剪影；两条长曲线明确翼的方向，胸部和尾叉保证小尺寸读成鸟。 |
| B · 校样剪口，存档 | [b-proof-ribbon.svg](b-proof-ribbon.svg) | 手绘切角校样片；燕是 `evenodd` 真实透明负形，背景可直接穿过。稳定几何外框带来秩序感，24px 时先读到纸片，再读到燕。 |
| 旧标志 | [original-swallow.svg](original-swallow.svg) | 旧生产标志的副本，仅供对照。 |

最终沿 C 方向继续，保持图片资产形式。A、B 留作初轮探索记录，不再作为默认选项。精修版本直接来自内置图像工具，未通过 SVG 重画或程序处理像素。

两枚存档 SVG 均使用 `0 0 128 128` 坐标和单一朱红 `#E84A3A`，没有外链、滤镜、字体或嵌入位图。本目录的页面只用于品牌预览，不连接 Gemini。

## 图像生成记录

方式：内置 `image_gen`；最终精修调用使用 `transparent_background: true`。未使用 CLI/API 回退，也未使用 Python 或其他图像处理程序修改生成图片。最终资产按原样复制到本目录。

项目资产：`docs/brand-candidates/c-folded-flight-refined.png`；初稿为 `docs/brand-candidates/c-folded-flight.png`。

最终精修文件 SHA-256：`ac84063b6f213c62b16fed796290dabc78c3e611c91d2f78cec49325204e19c6`。

初次生成源文件名：`exec-e64ab668-ea0a-43b8-b604-8f1a13504cca.png`；项目内使用上面的相对资产路径。

准确生成提示词：

```text
Use case: logo-brand.
Asset type: one standalone brand mark for Gemini Local Desk, a quiet desktop workbench where a person reviews AI proposals before local execution.
Primary request: design one original vermilion swallow emblem with the clarity of a cut-paper printer's mark. Explore a folded-flight direction: a broad upper wing turns upward like one deliberate fold in a proof sheet, balanced by a sweeping curved lower wing. It must still immediately read as a swallow: a compact rounded head with a small forward-pointing beak, a solid chest, and a deep open fork between two long tail streamers. Give the bird forward motion and controlled balance; use a recognizable animal silhouette rather than a radial star.
Style/medium: refined flat 2D vector-like silhouette, a single connected solid shape with a few purposeful negative-space openings, crisp smooth edges, no fine outlines. A design that can remain readable at 24 px.
Composition: one centered mark on a square canvas, entire mark visible, about 82 percent of canvas width and height, balanced optical margins. No presentation board or repeated variants.
Color palette: one flat vermilion red, approximately #E84A3A.
Background: genuinely transparent alpha; no background rectangle and no baked checkerboard.
Text: none.
Avoid: four-point AI sparkle, star, dart, ninja shuriken, paper airplane, checkmark, shield, lock, generic chat bubble, Google or Gemini logo, gradients, shadows, textures, glossy 3D, outlines, typography, watermark, decorative particles.
```

生成后使用内置工具做定向清理，锁定原轮廓、姿态、比例和翼内开口。初次仅凭原始 RGBA 预览误判其低透明度像素为可见散点；随后在真实 Chrome 中分别合成墨黑和校样白，确认常用尺寸没有可见散点或底雾，采用这次直接清理结果。

最终精修源文件名：`exec-b4ea90fd-75bb-41a5-8e62-627251a4f874.png`。

最终采用的准确编辑提示词：

```text
Use case: precise-object-edit.
Edit the supplied transparent logo only to clean its rendering. Preserve the exact swallow silhouette, pose, proportions, curved wing edges, head, beak, forked tail, and the single intentional internal cut in the upper wing.
Remove every stray red speck, pixel fragment, detached fragment, halo, and noisy fringe outside the intended continuous bird silhouette. Make the entire bird a single flat uniform vermilion #E84A3A, with clean smooth antialiased edges. Remove the existing subtle shading and texture. Preserve a genuinely transparent alpha background and the existing canvas size and placement. Do not add or remove anatomical shapes, do not add a box, text, outline, gradient, shadow, or decorative objects.
```

## 其他精修尝试（未采用）

曾用纯白实底重绘后再透明提取，两步提取版在 256px 校样白合成中有轻微底雾，最终未采用。两次调用均使用内置图像工具，未处理生成图片的像素。

白底母版源文件名：`exec-092dd4ff-f474-4975-aa99-f9fe1d9ec176.png`，`transparent_background: false`。

准确提示词：

```text
Use case: precise-object-edit.
Rebuild this exact selected swallow logo as a clean digital vector-style master on a perfectly uniform opaque white (#FFFFFF) background. Treat the reference only as the contour blueprint, not as a texture source.
Preserve the selected C design: right-facing rounded head and short beak, tall upward folded upper wing, sweeping lower wing, long deeply forked tail, overall pose and visual balance. Preserve the single intentional internal slit in the upper wing; make that slit slightly wider and cleaner so it remains distinct when reduced.
Reconstruct every contour with smooth deliberate geometric curves. The bird must be exactly one connected fully opaque flat shape in vermilion #E84A3A. Remove ALL isolated specks, dust, noisy pixels, ragged fringe, translucent patches, texture, shading, gradients and internal dirty color. All empty areas must be clean pure white, including the tail fork, space between wings, and the intentional wing slit. There are no detached red elements anywhere.
This is a finished vector-export appearance, not paper, print, paint, fabric, photography or a 3D object. Use ordinary crisp antialiased boundaries only. Keep the whole mark centered at the same scale, with about 9 percent empty margin, on a square canvas. No letters, words, watermarks, frame, shadow or additional shapes. Output ONE complete logo, not a comparison sheet.
```

透明提取尝试源文件名：`exec-9d42d8c9-4948-40c5-85f2-6cbf1bfb05fc.png`，`transparent_background: true`。

准确提示词：

```text
Use case: background-extraction.
Remove the white background from this clean red swallow logo. Preserve the exact selected silhouette, pose, proportions, head, beak, tall upper wing, sweeping lower wing, two long tail points and widened intentional upper-wing slit.
Output a production PNG with genuine transparent alpha: every empty white or near-white area outside the bird must have alpha exactly zero, including the tail fork and wing slit. Retain only the single connected red silhouette. There must be no isolated pixels, dust, speckles, white fringe or halo anywhere in the transparent canvas.
The interior of the bird should be fully opaque, one flat vermilion #E84A3A fill with no texture, shading or mottled color. Use a narrow smooth antialiased boundary only. Keep the canvas square and the logo at the same centered size. No black background, white background, checkerboard image, frame, text, shadow, outline or new shapes.
```

## 验证范围

- XML 解析了两枚候选 SVG 与当前标志副本，并在真实 Chrome 中成功解码。
- 独立 Chrome 会话检查桌面 1440 × 960 与窄屏 390 × 844，逐项查看深浅主题的 16 / 24 / 32 / 64 / 256px 图形和 48px 顶栏。最终 PNG 在这些尺寸下没有可见散点、底板或底雾。
- 检查页面无横向溢出，所有图片可解码，不请求外部资源；单选可通过方向键切换，键盘焦点可见，减少动态效果设置生效。
- 品牌页面检查使用独立 Chrome 环境，不接入真实 Gemini 聊天。工作台已采用与精修 PNG 相同内容的 `brand.png`；随工作台 2.1.0 分发。

页面可双击 `index.html` 离线打开，也可在仓库根目录运行：

```sh
python3 -m http.server 8769 --bind 127.0.0.1 --directory docs/brand-candidates
```

