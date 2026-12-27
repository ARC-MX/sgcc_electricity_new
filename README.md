**重要说明：**原作者@renhai-lab 已于2023年10将项目归档，原仓库不再更新。这个版本是在原仓库基础上大幅改动，在此向原作者表达谢意和致敬。验证码识别已经从最开始的在线商业API替换成离线神经网络检测版本，请使用本仓库的同学点个小星星，或者打赏鼓励。

添加微信通知后，我想这基本上就是这个插件的最终形态了，docker镜像压缩到300MB，后续可能只会在网站变动或者出问题才会更新，再次感谢大家的Star。

**注意** 有很多新手都在提交验证码不能识别的相关issue，特在此统一说明：国网每天有登录限制，每天只能登录有限的几次，超过限制验证码识别成功也不会登录成功。因此，诸如[issue47](https://github.com/ARC-MX/sgcc_electricity_new/issues/47),[issue50](https://github.com/ARC-MX/sgcc_electricity_new/issues/50),[issue29](https://github.com/ARC-MX/sgcc_electricity_new/issues/29)这些都是这个问题，以后就不做回复了。

### 入群方式

最近issue太多实在是回复不过来了，特此添加QQ交流群
通过为项目点star并微信打赏备注QQ名或QQ号等信息，入群会审核这些信息
[关于创建QQ付费群的说明](https://github.com/ARC-MX/sgcc_electricity_new/issues/78)

### 支付宝&微信 打赏码

<p align="center">
<img src="assets/Alipay.png"  width=200 style="margin-right: 70px";/>
<img src="assets/WeiChat.jpg"  width=200 style="margin-right: 70px">
<img src="assets/QQ_group.jpg"  width=200/" >
</p>

# ⚡️国家电网电力获取

[![Docker Image CI](https://github.com/ARC-MX/sgcc_electricity_new/actions/workflows/docker-image.yml/badge.svg)](https://github.com/ARC-MX/sgcc_electricity_new/actions/workflows/docker-image.yml)
[![Image Size](https://img.shields.io/docker/image-size/arcw/sgcc_electricity)](https://hub.docker.com/r/arcw/sgcc_electricity)
[![Docker Pull](https://img.shields.io/docker/pulls/arcw/sgcc_electricity?color=%2348BB78&logo=docker&label=pulls)](https://hub.docker.com/r/arcw/sgcc_electricity)

<p align="center">
<img src="assets/image-20230730135540291.png" alt="mini-graph-card" width="400">
<img src="assets/image-20240514.jpg" alt="mini-graph-card" width="400">
</p>

## 简介

本应用可以帮助你将国网的电费、用电量数据接入homeassistant，实现实时追踪家庭用电量情况；并且可以将每日用电量保存到数据库，历史有迹可循。具体提供两类数据：

1. 在homeassistant以实体显示：

   | 实体entity_id                          | 说明                                               |
   | -------------------------------------- | -------------------------------------------------- |
   | sensor.last_electricity_usage_xxxx     | 最近一天用电量，单位KWH、度。                      |
   | sensor.electricity_charge_balance_xxxx | 预付费显示电费余额，反之显示上月应交电费，单位元。 |
   | sensor.yearly_electricity_usage_xxxx   | 今年总用电量，单位KWH、度。                        |
   | sensor.yearly_electricity_charge_xxxx  | 今年总用电费，单位元。                             |
   | sensor.month_electricity_usage_xxxx    | 最近一个月用电量，单位KWH、度。                    |
   | sensor.month_electricity_charge_xxxx   | 上月总用电费，单位元。                             |
   | sensor.month_valley_usage_xxxx         | 当月谷时用电量，单位KWH、度。                      |
   | sensor.month_flat_usage_xxxx           | 当月平时用电量，单位KWH、度。                      |
   | sensor.month_peak_usage_xxxx           | 当月峰时用电量，单位KWH、度。                      |
   | sensor.month_tip_usage_xxxx            | 当月尖时用电量，单位KWH、度。                      |
   | sensor.prepay_balance_xxxx             | 预付费余额/应交金额（后付费账户），单位元。        |
2. 可选，近三十天每日用电量数据（SQLite数据库）
   数据库表名为 daily+userid ，在项目路径下有个homeassistant.db  的数据库文件就是；
   如需查询可以用

   ```
   "SELECT * FROM dailyxxxxxxxx;"
   ```

   得到如下结果：

<img src="assets/database.png" alt="mini-graph-card" width="400">

## 适用范围

1. 适用于除南方电网覆盖省份外的用户。即除广东、广西、云南、贵州、海南等省份的用户外，均可使用本应用获取电力、电费数据。
2. 不管是通过哪种哪种安装的homeassistant，只要可以运行python，有约1G硬盘空间和500M运行内存，都可以采用本仓库部署。

本镜像支持架构：

> - `linux/amd64`：适用于 x86-64（amd64）架构的 Linux 系统，例如windows电脑。
> - `linux/arm64`：适用于 ARMv8 架构的 Linux 系统，例如树莓派3+，N1盒子等。
> - `linux/armv7`，暂不提供 ARMv7 架构的 Linux 系统，例如树莓派2，玩客云等，主要原因是onnx-runtime没有armv7版本的库，用户可以参考 [https://github.com/nknytk/built-onnxruntime-for-raspberrypi-linux.git](https://github.com/nknytk/built-onnxruntime-for-raspberrypi-linux.git)自行安装库然后编译docker镜像。

## 选择登录方式

程序使用 Playwright 访问国网官网，从页面读取余额、电量和电费，通过 Home Assistant 的 [REST API](https://developers.home-assistant.io/docs/api/rest/) 更新传感器。

| 方式 | 配置 | 需要准备 |
| --- | --- | --- |
| 账号密码（默认） | `LOGIN_MODE=password` | 国网账号、密码及支持图片输入的模型 API Key |
| 网上国网 App 扫码 | `LOGIN_MODE=qr` | 已绑定电表的网上国网 App，无需密码和模型 API Key |
| 短信验证码（本机调试） | `LOGIN_MODE=password`、`DEBUG_MODE=true` | 手机号、图形界面及模型 API Key |

扫码模式只在用户发起请求后生成二维码。登录失效时需重新扫码，程序不会自动切换到密码登录。国网仍可能要求额外安全验证。

# 安装与部署

## 0）获取大模型 API Key（扫码用户跳过此节）

本项目使用**硅基流动（SiliconFlow）** 的 **Qwen/Qwen3.5-35B-A3B** 多模态大模型自动解算国家电网验证码。支持任意 OpenAI 兼容 API。

### 注册步骤

> **🎁 推荐链接：https://cloud.siliconflow.cn/i/2JCjsjdB（邀请码 `2JCjsjdB`），点击注册即赠 16元代金券（充值一分钱后可使用）！**

<p align="center">
<img src="assets/share_sf-2JCjsjdB.png" alt="硅基流动注册二维码" width="250">
</p>

1. 注册 [硅基流动账号](https://cloud.siliconflow.cn/i/2JCjsjdB)：`https://cloud.siliconflow.cn/i/2JCjsjdB`（邀请码 `2JCjsjdB`），新用户赠16元代金券（充值一分钱后可使用）。
2. 在控制台创建 API Key。
3. 配置到 `.env` 文件：
   ```bash
   LLM_API_KEY="sk-xxxxx"
   ```

### 费用说明

`Qwen3.5-35B-A3B` 输入仅 **¥0.0004 / K tokens**，每次验证码解算约 500 token，个人使用几乎免费。也可切换其他**多模态模型**：

| 模型                             | 输入价格          | 备注     |
| -------------------------------- | ----------------- | -------- |
| `Qwen/Qwen3.5-35B-A3B`         | ¥0.0004/K tokens | 推荐     |
| `Qwen/Qwen2.5-VL-72B-Instruct` | ¥0.004/K tokens  | 更准确   |
| `gpt-4o`                       | ~¥0.015/K tokens | OpenAI   |
| `doubao-seed-2-0-pro`          | ~¥0.004/K tokens | 火山引擎 |

> **注意：DeepSeek 全系列（V3/V4/R1）均为纯文本模型，不支持图片识别，无法用于验证码解算。**

### 我们使用的模型

本项目通过 OpenAI 兼容接口调用 **`Qwen/Qwen3.5-35B-A3B`** 多模态模型，能够准确识别：

- **图标点击验证码**：匹配参考图标到大图网格位置 → 返回点击坐标
- **文字顺序验证码**：读取提示文字顺序 → 在候选区定位汉字 → 按序点击
- **滑块验证码**：识别缺口位置 → 计算拖动距离

---

## 1）注册国家电网账户

首先要注册国家电网账户，绑定电表，并且可以手动查询电量

注册网址：[https://www.95598.cn/osgweb/login](https://www.95598.cn/osgweb/login)

## 2）获取HA token

  token获取方法参考[https://blog.csdn.net/qq_25886111/article/details/106282492](https://blog.csdn.net/qq_25886111/article/details/106282492)

## 3）Docker 部署

### 准备配置

已有部署请保留原来的 `.env`，不要用示例文件覆盖。试用前请在旧部署目录执行 `docker compose down`，保留数据目录并释放容器名。只执行 `docker stop` 仍会占用 `sgcc_electricity` 这个名字。

**试用 PR #294**。在新的目录检出 PR 源码，先配置挂载，再启动服务。以下命令适用于使用 v1.8.1 Playwright 镜像的 Docker Compose 环境。

```bash
git clone https://github.com/ARC-MX/sgcc_electricity_new.git sgcc-pr294
cd sgcc-pr294
git fetch origin refs/pull/294/head
git switch --detach FETCH_HEAD
test -f scripts/sgcc_session.py
cp example.env .env
cat > docker-compose.override.yml <<'YAML'
services:
  sgcc_electricity_app:
    volumes:
      - ./scripts:/app:ro
YAML
```

此配置保留原来的 `/data` 挂载，用当前源码覆盖镜像内的 `/app`。确认 `docker compose config --quiet` 通过后再继续。使用已包含扫码功能的正式镜像时，可跳过 PR 检出和挂载，首次安装只需克隆主仓库并复制配置。

```bash
# 仅限正式镜像，已执行上方试用步骤的用户请跳过
git clone https://github.com/ARC-MX/sgcc_electricity_new.git
cd sgcc_electricity_new
cp example.env .env
```

编辑 `.env`。以下为扫码模式的最小示例，HA 地址应能从容器内访问。

```dotenv
LOGIN_MODE=qr
HASS_URL=http://homeassistant.local:8123
HASS_TOKEN=替换为自己的长期访问令牌
```

使用密码登录时，将 `LOGIN_MODE` 改为 `password`，并按 [example.env](example.env) 设置 `PHONE_NUMBER`、`PASSWORD`、`LLM_API_KEY` 和模型参数。其他可选配置也见该文件。

| 参数 | 说明 |
| --- | --- |
| `IGNORE_USER_ID` | 不需要更新的完整户号，用英文逗号分隔。抓取和缓存重发都会跳过这些户号。 |
| `DAILY_FETCH_DAYS` | 默认取近 7 天。官网提供「近30天」时可设置为 `30`。若无法确认查询范围，日志会提示并保留切换前的数据。 |
| `JOB_START_TIME` | 默认 `07:00`。启动时随机前后调整最多 10 分钟，每天执行两次，间隔 12 小时。 |
| `CACHE_REPUBLISH_INTERVAL` | 默认每 60 分钟向 HA 重发当天缓存。缓存过期时等待定时抓取，不会因重发失败而反复登录。 |
| `DATA_RETENTION_DAYS` | 数据库中每日明细的保留天数，与页面查询范围独立。 |

### 启动服务

```bash
docker compose up -d
docker compose logs --tail=30 sgcc_electricity_app
```

启动时优先恢复当天缓存。没有可用缓存时，密码模式会尝试登录，扫码模式会尝试恢复已保存的会话。首次使用扫码模式时，提示「无法读取国网会话」是正常的，继续下一步即可。

### 扫码登录与重新登录

1. 在 Docker 主机上执行以下命令。若已修改容器名，请将 `sgcc_electricity` 替换为实际名称。

   ```bash
   docker exec sgcc_electricity python3 /app/sgcc_session.py
   docker logs -f --tail 10 sgcc_electricity
   ```

2. 等待日志出现「请用网上国网 App 扫码并确认登录」。按 Ctrl+C 退出日志查看，再将二维码复制到仅自己可访问的目录。

   ```bash
   qr_dir=$(mktemp -d)
   docker cp sgcc_electricity:/data/sgcc_session/login.png "$qr_dir/login.png"
   echo "$qr_dir/login.png"
   ```

3. 打开输出路径中的图片，用网上国网 App 扫码并确认登录，随后删除本地副本。服务最多等待 180 秒，官网二维码可能提前过期。容器内的图片会在跳转或超时后删除。

   ```bash
   rm "$qr_dir/login.png"
   rmdir "$qr_dir"
   ```

4. 扫码成功后立即抓取数据。后续任务复用同一个浏览器标签页，优先通过官网的站内导航切换余额和用电量页面；扫码模式还会将浏览器配置持久化到 `/data/sgcc_session/profile/`，容器重启后可自动复用登录态。如果二维码已过期，请等本次等待结束再重新执行第 1 步。

如需确认定时抓取能否复用会话，可以在首次抓取结束后手动请求一次。该命令不会生成二维码，也不会改动定时计划。

```bash
docker exec sgcc_electricity python3 /app/sgcc_session.py --fetch
docker logs --since 2m -f sgcc_electricity
```

如日志显示「国网要求安全验证」，程序会保留当前标签页并暂停抓取。已配置图形桌面的用户可在启动前设置 `QR_HEADLESS=false`，在该浏览器内手动完成官网验证，再执行一次 `--fetch`。默认的无界面模式无法直接操作网页，可按第 1 步重新扫码，扫码后仍可能需要额外验证。请勿连续发起抓取或反复重启容器。

日志里的「正在从缓存重新推送」仅表示重发本地数据，核对最新用电日期请查看「最近用电」记录。

**保护登录凭据**：`/data/sgcc_session/`（含 `state.json` 和 `profile/`）保存了登录会话。不要公开二维码、会话目录、缓存、完整日志或 `.env`。更换账号前，请停止服务并移走原数据目录里的 `sgcc_session/` 和 `sgcc_cache.json`，避免重发旧账号数据。

### 确认 HA 收到数据

运行 `docker logs --tail 60 sgcc_electricity`，核对「获取到 … 个户号，需更新 … 个」和「最近用电」的日期。官网缺失的日用电量（如 `-`）会跳过，最近有效日期可能早于昨天。

在 HA 的「开发者工具 → 状态」中搜索 `sensor.last_electricity_usage_xxxx`、`sensor.month_electricity_usage_xxxx` 和 `sensor.yearly_electricity_usage_xxxx`。将 `xxxx` 替换为用电户号的末四位。月度数据取最新一期账单。

如需配置模板传感器，可参考下面的 `configuration.yaml` 示例，替换所有 `_xxxx` 后缀。

```yaml
template:
  - trigger:
      - platform: event
        event_type: state_changed
        event_data:
          entity_id: sensor.electricity_charge_balance_xxxx
    sensor:
      - name: electricity_charge_balance_xxxx
        unique_id: electricity_charge_balance_xxxx
        state: "{{ states('sensor.electricity_charge_balance_xxxx') }}"
        state_class: measurement
        unit_of_measurement: "CNY"
        device_class: monetary

  - trigger:
      - platform: event
        event_type: state_changed
        event_data:
          entity_id: sensor.last_electricity_usage_xxxx
    sensor:
      - name: last_electricity_usage_xxxx
        unique_id: last_electricity_usage_xxxx
        state: "{{ states('sensor.last_electricity_usage_xxxx') }}"
        state_class: measurement
        unit_of_measurement: "kWh"
        device_class: energy

  - trigger:
      - platform: event
        event_type: state_changed
        event_data:
          entity_id: sensor.month_electricity_usage_xxxx
    sensor:
      - name: month_electricity_usage_xxxx
        unique_id: month_electricity_usage_xxxx
        state: "{{ states('sensor.month_electricity_usage_xxxx') }}"
        state_class: measurement
        unit_of_measurement: "kWh"
        device_class: energy

  - trigger:
      - platform: event
        event_type: state_changed
        event_data:
          entity_id: sensor.month_electricity_charge_xxxx
    sensor:
      - name: month_electricity_charge_xxxx
        unique_id: month_electricity_charge_xxxx
        state: "{{ states('sensor.month_electricity_charge_xxxx') }}"
        state_class: measurement
        unit_of_measurement: "CNY"
        device_class: monetary

  - trigger:
      - platform: event
        event_type: state_changed
        event_data:
          entity_id: sensor.yearly_electricity_usage_xxxx
    sensor:
      - name: yearly_electricity_usage_xxxx
        unique_id: yearly_electricity_usage_xxxx
        state: "{{ states('sensor.yearly_electricity_usage_xxxx') }}"
        state_class: total_increasing
        unit_of_measurement: "kWh"
        device_class: energy

  - trigger:
      - platform: event
        event_type: state_changed
        event_data:
          entity_id: sensor.yearly_electricity_charge_xxxx
    sensor:
      - name: yearly_electricity_charge_xxxx
        unique_id: yearly_electricity_charge_xxxx
        state: "{{ states('sensor.yearly_electricity_charge_xxxx') }}"
        state_class: total_increasing
        unit_of_measurement: "CNY"
        device_class: monetary

  - trigger:
      - platform: event
        event_type: state_changed
        event_data:
          entity_id: sensor.month_valley_usage_xxxx
    sensor:
      - name: month_valley_usage_xxxx
        unique_id: month_valley_usage_xxxx
        state: "{{ states('sensor.month_valley_usage_xxxx') }}"
        state_class: measurement
        unit_of_measurement: "kWh"
        device_class: energy

  - trigger:
      - platform: event
        event_type: state_changed
        event_data:
          entity_id: sensor.month_flat_usage_xxxx
    sensor:
      - name: month_flat_usage_xxxx
        unique_id: month_flat_usage_xxxx
        state: "{{ states('sensor.month_flat_usage_xxxx') }}"
        state_class: measurement
        unit_of_measurement: "kWh"
        device_class: energy

  - trigger:
      - platform: event
        event_type: state_changed
        event_data:
          entity_id: sensor.month_peak_usage_xxxx
    sensor:
      - name: month_peak_usage_xxxx
        unique_id: month_peak_usage_xxxx
        state: "{{ states('sensor.month_peak_usage_xxxx') }}"
        state_class: measurement
        unit_of_measurement: "kWh"
        device_class: energy

  - trigger:
      - platform: event
        event_type: state_changed
        event_data:
          entity_id: sensor.month_tip_usage_xxxx
    sensor:
      - name: month_tip_usage_xxxx
        unique_id: month_tip_usage_xxxx
        state: "{{ states('sensor.month_tip_usage_xxxx') }}"
        state_class: measurement
        unit_of_measurement: "kWh"
        device_class: energy

  - trigger:
      - platform: event
        event_type: state_changed
        event_data:
          entity_id: sensor.prepay_balance_xxxx
    sensor:
      - name: prepay_balance_xxxx
        unique_id: prepay_balance_xxxx
        state: "{{ states('sensor.prepay_balance_xxxx') }}"
        state_class: measurement
        unit_of_measurement: "CNY"
        device_class: monetary
```

配置完成后重启HA, 刷新一下HA界面

<img src="assets/restart.jpg" alt="restart.jpg" style="zoom: 50%;" />

### 更新镜像

```bash
docker compose pull
docker compose up -d
```

如果试用时创建了仅用于挂载源码的 `docker-compose.override.yml`，切回包含新功能的正式镜像前先移走该文件。更新镜像会重建容器。扫码模式下请检查下一次抓取日志，确认会话仍然有效。

## 4）ha内数据展示

<img src="assets/edit1.jpg" alt="edit1.jpg" style="zoom: 50%;" />

结合[mini-graph-card](https://github.com/kalkih/mini-graph-card) 和[mushroom](https://github.com/piitaya/lovelace-mushroom)实现美化效果：

<img src="assets/Ha-mini-card.jpg" alt="Ha-mini-card.jpg" style="zoom: 50%;" />

将下面中的_xxxx 替换为自己log中的_xxxx后缀。

```yaml
type: vertical-stack
cards:
  - type: custom:mini-graph-card
    entities:
      - entity: sensor.last_electricity_usage_xxxx
        name: 国网每日用电量
        aggregate_func: first
        show_state: true
        show_points: true
        icon: mdi:lightning-bolt-outline
      - entity: sensor.electricity_charge_balance_xxxx
        name: 电费余额
        aggregate_func: first
        show_state: true
        show_points: true
        color: "#e74c3c"
        icon: mdi:cash
        y_axis: secondary
    group_by: date
    hour24: true
    hours_to_show: 240
    lower_bound: 0
    upper_bound: 10
    lower_bound_secondary: 0
    upper_bound_secondary: 120
    show:
      icon: false
  - type: horizontal-stack
    cards:
      - graph: none
        type: sensor
        entity: sensor.month_electricity_charge_xxxx
        detail: 1
        name: 上月电费
        icon: ""
        unit: 元
      - graph: none
        type: sensor
        entity: sensor.month_electricity_usage_xxxx
        detail: 1
        name: 上月用电量
        unit: 度
        icon: mdi:lightning-bolt-outline
  - type: horizontal-stack
    cards:
      - animate: true
        entities:
          - entity: sensor.yearly_electricity_usage_xxxx
            name: 今年总用电量
            aggregate_func: first
            show_state: true
            show_points: true
        group_by: date
        hour24: true
        hours_to_show: 240
        type: custom:mini-graph-card
      - animate: true
        entities:
          - entity: sensor.yearly_electricity_charge_xxxx
            name: 今年总用电费用
            aggregate_func: first
            show_state: true
            show_points: true
        group_by: date
        hour24: true
        hours_to_show: 240
        type: custom:mini-graph-card
```

## 5）电量通知

  更新电费余额不足提醒，在.env里设置提醒余额。目前我是用[pushplus](https://www.pushplus.plus/)的方案，注册pushplus然后，获取token，通知给谁就让谁注册并将token填到.env中
  token获取方法参考[https://cloud.tencent.com/developer/article/2139538](https://cloud.tencent.com/developer/article/2139538)

# 其他

> 当前作者：[https://github.com/ARC-MX/sgcc_electricity_new](https://github.com/ARC-MX/sgcc_electricity_new)
>
> 原作者：[https://github.com/louisslee/sgcc_electricity](https://github.com/louisslee/sgcc_electricity)，原始[README_origin.md](归档/README_origin.md)。

## 我的自定义部分包括：

增加的部分：

- 增加近30天每日电量写入数据库（默认mongodb），其他数据库请自行配置。
  - 添加配置默认增加近 7 天每日电量写入数据, 可修改为 30 天, 因为国网目前[「要签约智能交费才能看到30天的数据，不然就只能看到7天的」](https://github.com/ARC-MX/sgcc_electricity_new/issues/11#issuecomment-2158973048)。【注意：开通智能缴费后电费可能从「后付费」变为「预付费」，也就是「欠费即停电」，习惯了每月定时按账单缴费的需要注意，谨防停电风险】
- 将间歇执行设置为定时执行: JOB_START_TIME，24小时制，例如"07:00”则为每天早上7点执行，启动时优先恢复当天缓存，每 12 小时执行一次
- 给last_daily_usage增加present_date，用来确定更新的是哪一天的电量。一般查询的日期会晚一到两天。
- 对configuration.yaml中自定义实体部分修改。

## 重要修改通知

* 2024-06-13：SQLite替换MongoDB，原因是python自带SQLite3，不需要额外安装，也不再需要MongoDB镜像。
* 2024-07-03：新增每天定时执行两次，添加配置默认增加近 7 天每日电量写入数据, 可修改为 30 天。
* 2024-07-05：新增余额不足提醒功能。
* 2024-12-10：新增忽略指定用户ID的功能：针对一些用户拥有充电或者发电账户，可以使用 IGNORE_USER_ID 环境变量忽略特定的ID。
* 2025-01-05：新增Homeassistant Add-on部署方式。
* 2025-05-01：**重大更新**：验证码识别从 ONNX 升级为**大模型（LLM）视觉识别**。浏览器反检测升级为 **Playwright + CloakBrowser**。
* 2025-05-20：Playwright + Chrome 反检测标志位方案，全面支持 ARMv6/v7 平台。
* 2025-07-24：**架构升级**：数据获取优先 Vue 状态注入（一次性提取全部数据），DOM 解析兜底。新增 DEBUG_MODE 短信登录 + 文字顺序验证码 LLM 识别。分时电量传感器优先使用账单数据。移除 Selenium 遗留代码。
  2025-05-15：新增**分时电量传感器**（谷/平/峰/尖）、**预付费余额传感器**、**应交金额传感器**；支持 Vue 状态直接注入提取数据。

### TO-DO

- [X] 增加离线滑动验证码识别方案 → 已升级为 LLM 视觉方案
- [X] 添加默认推送服务，电费余额不足提醒
- [X] 添加Homeassistant Add-on安装方式，在此感谢[Ami8834671](https://github.com/Ami8834671), [DuanXDong](https://github.com/DuanXDong)等小伙伴的idea和贡献
- [X] 添加大模型（LLM）验证码识别方案（硅基流动 Qwen）
- [X] 添加 CloakBrowser 反检测浏览器支持
- [X] 扫码模式保存国网会话（Docker 中为 `/data/sgcc_session/state.json`）
- [X] 添加 DEBUG_MODE 短信登录 + 文字顺序验证码 LLM 识别
- [X] 数据获取优先 Vue 状态注入，DOM 解析兜底
- [X] 分时电量传感器优先账单数据
- [ ] 添加 Home Assistant integration
- [X] 添加分时电量传感器（谷/平/峰/尖）在此感谢[renxiaoyaoo](https://github.com/renxiaoyaoo)的实现思路
- [X] 添加预付费余额/应交金额传感器
- [ ] 添加置Homeassistant integration

## **技术交流群**

由于现在用户越来越多，稍有问题大家就在github上发issue，我有点回复不过来了，故创建一个付费加入的QQ群。该群只是方便大家讨论，不承诺技术协助，我想大多数用户参考历史issue和文档都能解决自己的问题

### 再次说明，希望大家通过认真看文档和浏览历史issue解决问题，毕竟收费群不是开源项目的本意。
