# PRISM Studio — 工作室团队搭建手册（一人版）

> 目标：在不注册公司、不注册个体户的前提下，先把 **PRISM Studio** 作为一个“工作室团队”运转起来。
> 团队载体 = GitHub Organization；团队 = `core` team；对外显示名 = **PRISM Studio**。
> 仓库 `PrismQuant` 暂留个人账号 `Alan-su712`，等公开时再转入组织（本文件 Phase 2）。

## 现状

| 项 | 值 |
| --- | --- |
| 组织登录名（login） | `prismquant-studio`（GitHub 组织与个人账号均未占用） |
| 对外显示名（Display name） | **PRISM Studio** |
| 所有者 | `Alan-su712`（你） |
| 旗舰仓库 | `PrismQuant`（当前在个人账号下，私有） |
| 团队规模 | 1 人（Founder / Maintainer / Release Manager 均由你兼任） |

`prism-studio` 这个 login 已被占用（2026-01-25 由其他账号创建的组织，显示名恰好也叫 "Prism Studio"），因此换用 `prismquant-studio`；对外显示名不受影响。

## Phase 0 — 你手动创建组织（约 2 分钟，GitHub 不支持 API 建组织）

1. 打开 <https://github.com/account/organizations/new>
2. **Organization account name**：`prismquant-studio`
3. **Contact email**：你的 GitHub 邮箱
4. **This organization belongs to**：`My personal account`
5. Plan 选 **Free**，同意条款，点 **Create organization**
6. 创建后进入 `Settings → Profile`：
   - **Display name**：`PRISM Studio`
   - **Description**：`Evidence-first, local-first quant research studio.`
   - **Avatar**：上传 `docs/assets/prism_studio_avatar.png`（已生成，512×512）
   - **Website / Location**：暂留空（不虚构域名）

## Phase 1 — 建好后我接手（需要一次授权）

你要做的只有一步：

```powershell
gh auth refresh -h github.com -s admin:org,write:org
```

然后告诉我“组织建好了”，我会自动完成：

1. 创建团队 `core`（visible），把你加入；
2. 创建组织资料仓库 `prismquant-studio/.github`，写入 `profile/README.md`（内容 = 本仓 `docs/ORG_PROFILE_README.md`）；
3. 组织安全设置：要求 2FA、限制第三方 OAuth App、启用 Dependabot alerts / secret scanning（免费公开仓可用项）；
4. 校验组织主页渲染与链接。

## Phase 2 — 公开时把仓库放进组织（现在不做）

二选一：

- **方案 A（推荐）**：用 `scripts/prepare_public_repo.py` 生成干净历史，在组织下新建公开仓 `prismquant-studio/PrismQuant` 首推；
- **方案 B**：在 GitHub 网页把 `Alan-su712/PrismQuant` Transfer 到 `prismquant-studio`（保留 star/issue 历史，但仓库历史包含开发过程）。

两种方案都要同步：

```powershell
git remote set-url origin https://github.com/prismquant-studio/PrismQuant.git
```

并更新 README 徽章、CITATION、SECURITY/CODE_OF_CONDUCT 的联系链接（当前仍指向个人账号，公开前统一替换）。

## 一人团队的运转规则

| 角色 | 现在由谁担任 | 职责 |
| --- | --- | --- |
| Founder / Org Owner | Alan | 方向、发布否决权、安全响应 |
| Maintainer | Alan | issue triage、PR 审查、模块契约与测试门禁 |
| Release Manager | Alan | 版本号、CHANGELOG、签名 manifest、release workflow |

节奏（写进 `GOVERNANCE.md` 的“一人阶段”小节）：

- 每周一次 issue triage，只推进 `ROADMAP.md` 中一个里程碑；
- 每次发布必须：全量 pytest 绿 → `ruff --select F` → `release-audit` → Ed25519 签名 manifest → `verify-release`；
- 对外口径统一用 **PRISM Studio**，不使用 Inc./Ltd./公司/个体户等字样；
- 权限只走 team（`core`），不直接给个人账号加仓库协作者。

## 检查清单

- [ ] Phase 0 组织创建完成（`prismquant-studio`，Display name `PRISM Studio`）
- [ ] `gh auth refresh -s admin:org,write:org` 已执行
- [ ] `core` team 已创建
- [ ] `.github/profile/README.md` 已发布并渲染正常
- [ ] 2FA 要求 / secret scanning / Dependabot 已开启
- [ ] 公开时执行 Phase 2，并全量替换旧 URL
