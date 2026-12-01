# 素材与出处

网页所需的全部素材都在 `static/art/`。下列链接只用于署名与溯源，运行游戏时不会请求。

## 原创美术

- `seal.svg`：项目印章标识。
- `arena-gate.svg`：牌桌中央的老北门线稿。
- `campus-reader.svg`：首页卡面人物插画。
- 牌桌、卡面、席位与头像框为本项目原创；26 名同窗均为校园生活原型的虚构角色。

## 校园照片

| 文件 | 来源 | 处理 |
| --- | --- | --- |
| `old-gate.webp`、`old-gate-ink.webp` | [Gate of USTC.JPG](https://commons.wikimedia.org/wiki/File:Gate_of_USTC.JPG)，Ryanli，[CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/) | 缩放转码；首页版调色，两份改编同样按 CC BY-SA 3.0 提供 |
| `library.webp` | 用户提供的东区图书馆主馆照片（2026-11-29 替换原维基共享资源图） | 按页面横幅比例裁剪，转码 |

## 字体

[Noto Sans SC](https://github.com/google/fonts/tree/main/ofl/notosanssc)、
[Noto Serif SC](https://github.com/google/fonts/tree/main/ofl/notoserifsc) 与用于牌桌按钮的[马善政楷书](https://github.com/google/fonts/tree/main/ofl/mashanzheng) WOFF2 子集均采用 SIL Open Font License 1.1。许可原文在 `static/art/sans-OFL.txt`、`static/art/serif-OFL.txt`、`static/art/brush-OFL.txt`。

## 说明

`static/art/` 中另有少量旧版人物画像与校园插画，当前界面不再引用；保留它们不影响启动与游戏。若需精简发布包，可自行删除未被 `index.html`、`app.js` 与 CSS 引用的文件。
