# 荣浩燃气 Home Assistant 集成

这是我为 Home Assistant 写的荣浩燃气自定义集成，用来读取荣浩能源燃气云平台中的账户、燃气表和用气记录。这个项目不是荣浩能源官方项目，接口或平台规则变化后，集成可能需要跟着调整。

## 我做了什么

安装以后，我可以在 Home Assistant 里看到这些数据：

- 账户余额和气量余额
- 燃气表当前读数和累计用气量
- 最近一次购气金额
- 最近一次用气量、用气金额和用气时间
- 最近 30 天用气统计
- 最近 12 个月用气统计
- 最近一次从平台刷新数据的时间
- `ronghao_gas.refresh` 手动刷新服务

数据来自荣浩燃气云平台，默认按配置的时间间隔自动刷新。我目前提供 6、8、10、12 和 24 小时几种轮询间隔，默认值为 12 小时。若平台对请求频率、登录状态或接口参数做了限制，Home Assistant 里的数据可能会暂时变成不可用。

## 通过 HACS 安装

这个仓库已经按 HACS 的集成结构整理。若仓库已经进入 HACS 默认市场，可以直接搜索“荣浩燃气”安装；如果还没有进入默认市场，可以先在 HACS 中添加这个自定义仓库：

1. 打开 HACS，进入“集成”。
2. 点击右上角菜单，选择“自定义仓库”。
3. 填写 `https://github.com/zxs1216/ronghao_gas`。
4. 类型选择“集成”，保存后搜索并安装“荣浩燃气”。
5. 安装完成后重启 Home Assistant。

以后我发布新的 GitHub 版本和标签，HACS 就可以识别更新并提示升级。升级前建议先确认当前集成能够正常读取数据；如果升级后出现问题，可以在 HACS 中回退到之前的版本。

## 手动安装

把仓库中的 `custom_components/ronghao_gas` 整个目录复制到 Home Assistant 配置目录的 `custom_components/` 下，最终目录结构应为：

```text
config/
└── custom_components/
    └── ronghao_gas/
        ├── __init__.py
        ├── api.py
        ├── config_flow.py
        ├── const.py
        ├── coordinator.py
        ├── manifest.json
        ├── sensor.py
        ├── services.yaml
        ├── strings.json
        ├── translations/
        └── brand/
```

复制完成后重启 Home Assistant，然后在“设置 → 设备与服务 → 添加集成”中搜索“荣浩燃气”。

## 添加集成时需要填写什么

在添加页面中，我需要填写荣浩燃气平台账号对应的接口参数：

- Bearer Token
- 用户 ID（`userId`）
- 用户档案 ID（`userfilesId`）
- 用户信息 ID（`userinfoId`）
- 微信 openid（`open_id`，2026 年 12 月改版后必填）
- 分公司代码（`filiale`，默认 `tianchang`）
- RSA 公钥
- API 地址（一般保持默认值 `https://www.rhwxsf.com/ronghao`）

这些参数需要从你自己的荣浩燃气账号抓包结果中取得。不同账号的参数不能混用。

### 如何获取 Bearer Token 和 RSA 公钥

小程序从 2026 年起改用「RSA-OAEP 交换密钥 + AES-256-GCM 加密数据」的混合加密方案，因此集成除了 Token 之外还需要同一会话的 RSA 公钥。

1. 在微信中打开荣浩燃气小程序并完成登录。
2. 用抓包工具（Reqable、Fiddler、mitmproxy 等）捕获请求，找到任意 `www.rhwxsf.com/ronghao/rs/...` 的 POST 请求。
3. **Bearer Token**：取请求头 `Authorization: Bearer xxxx` 中的 `xxxx` 部分（去掉 `Bearer ` 前缀）。
4. **RSA 公钥**：小程序会话的公钥存放在浏览器本地存储键 `v4-ek` 中；也可用开发者工具在小程序 WebView 的 localStorage/IndexedDB 中查找以 `MIIBIjANBgkqhkiG9w0BAQEF` 开头的 Base64 字符串（约 392 个字符）。
5. 填入集成配置时，RSA 公钥支持纯 Base64(DER) 或 PEM 两种格式。

> **重要**：Token 与 RSA 公钥必须来自同一次登录会话。小程序重新登录后两者都会变化，需要重新抓包更新。Token 失效或公钥不匹配时，集成会提示重新验证（Reauth），按提示填入新值即可。

## 凭据自动更新（v3.4.0 新增）

小程序重新登录后 Token 与公钥都会更换，手动重新抓包比较麻烦。v3.4.0 起集成内置了凭据推送接口（webhook），配合电脑上的同步脚本可以实现全自动续期：

1. 集成为每个配置注册一个固定推送地址（可在集成的「配置选项」页看到）：

   ```text
   http://<HA 地址>/api/webhook/ronghao_gas_<用户信息ID>
   ```

2. 在保持微信 PC 客户端登录的电脑上，运行同步脚本定时把本地存储中最新的 Token 与公钥推送到该地址：

   ```json
   {
     "bearer_token": "新的 token",
     "rsa_public_key": "新的公钥（Base64 或 PEM）"
   }
   ```

3. 集成收到后自动校验格式、更新配置并立即重新拉取数据，无需人工重新验证。

说明与限制：

- webhook 仅允许局域网访问。
- 新凭据的唯一来源是小程序被打开后产生的登录会话；若长时间没有在电脑微信中打开过小程序，本地存储中的凭据也会过期，此时需要打开一次小程序让会话刷新。
- 推送前建议先用真实接口验证凭据有效性，避免把已过期的值覆盖进集成（参考脚本 `sync_ronghao_credentials.py` 的做法）。
- 你要是也有别的办法能拿到有效凭据，POST 过来就行。

## 实体和服务

集成会创建一台“荣浩燃气”设备，并提供账户余额、气量余额、燃气表读数、累计用气量、最近购气金额、最新用气量、最新用气金额、近 30 天用气数、近 12 个月用气数、最近一次用气时间、最近一次刷新时间以及燃气卡片数据等传感器。

需要立即更新时，可以在开发者工具中调用：

```yaml
service: ronghao_gas.refresh
```

也可以在服务数据中指定某一个配置项的 `entry_id`；不填写时会刷新所有荣浩燃气配置项。

## 安全说明

Bearer Token、用户 ID、RSA 公钥都是个人账号数据。我没有把这些值写入仓库，也不建议把它们提交到 Git、截图、问题反馈或公开聊天中。添加集成时输入的凭据由 Home Assistant 保存，仓库只提供代码和配置流程。

## 当前版本

当前发布版本是 **3.5.1**。

3.5.1 补了 3.5.0 的一个漏网之鱼：`rs/logic/queryUserInformation` 现在也要求请求体带 `f_open_id`，不带会返回 400「缺少微信标识或微信标识不一致」，配置报「设置失败，将重试」。现在这个调用会自动把 `open_id` 合并进请求体。

3.5.0 是我为荣浩燃气 2026 年 12 月那次改版做的适配。那次他们把整套接口重排了：查表具改走 `rs/bound-user/logic/searchUserMeterByParam`，请求体里必须带微信 openid，还要求所有请求头都带 `componentdir`；购气记录和抄表记录也换成了 `...ToNewParams/params` 的形式。不改的话，实体会直接变成不可用。

这次我做了这些调整：

- 配置项新增 `open_id`（微信 openid）和 `filiale`（分公司代码，默认 `tianchang`）。
- 三个接口切到新版路径，并统一补上 `componentdir` 请求头。
- 凭据推送 webhook 现在也接受 `f_open_id`，本地同步脚本推送时会自动写进配置，不用我手动填。
- 公众号菜单进小程序的流程没变，所以无值守方案照旧能用。

3.4.0 主要做了这些事情：

- 新增凭据自动更新：每个配置注册固定 webhook（`/api/webhook/ronghao_gas_<用户信息ID>`，仅局域网），推送新的 Bearer Token 与 RSA 公钥即可自动应用并刷新，无需人工重新验证。
- 配置选项页展示推送地址，方便本地同步脚本对接。
- 兼容 PEM 与 Base64(DER) 两种公钥格式的推送。

3.3.0 主要做了这些事情：

- 适配荣浩燃气小程序 2026 年的新加密方案：RSA-OAEP(SHA-256) 交换会话密钥 + AES-256-GCM 加密请求与响应，请求头补充 `X-Sec`/`X-Rand`/`X-Ts`。
- 接口从 `rs/logic/searchUserMeter` 迁移到 `rs/logic/searchUserMeterByParam`，请求体改为 `{"f_userinfo_id": <id>}`。
- 配置项「AES 密钥」改为「RSA 公钥」，新增 Reauth 重新验证流程。
- 默认接口地址改为 HTTPS。

3.2.3 主要做了这些事情：

- 按 HACS 推荐方式整理为 `custom_components/ronghao_gas` 目录结构。
- 补充 HACS 仓库元数据、文档地址和问题反馈地址。
- 完善中文安装说明、配置说明、实体说明和安全提醒。
- 保持现有荣浩燃气数据读取和手动刷新功能。

## 更新和反馈

我会在 GitHub 发布新版本，并通过版本标签记录每次更新。使用中如果遇到登录失败、数据不刷新、实体变成不可用或接口返回格式变化，可以到 [Issues](https://github.com/zxs1216/ronghao_gas/issues) 提交问题。反馈时请说明 Home Assistant 版本、集成版本和错误日志，但不要贴出 Bearer Token、AES 密钥或完整账号信息。

## 免责声明

这是我个人维护的 Home Assistant 社区集成，与荣浩能源及其官方应用没有隶属关系。使用者需要自行确认接口使用、账号安全和平台服务条款；因第三方平台变更造成的不可用，不代表 Home Assistant 官方承诺。

