# play-sub-offer-monitor

Google Play 订阅目录监控工具。**只读**，不下载商品，不提交订单，不碰支付方式。

它回答三个问题：

1. 有没有新 offer 出现？（发现）
2. 已有 offer 有没有变化？（漂移）
3. 这个目录的形状，是否给后端留下了「小额付款换全量权益」的口子？（结构风险）

---

## 快速开始

不需要登录任何账号，不需要 adb，不需要模拟器。

```bash
python monitor.py                      # 用内置 Google One 目录跑一次
python monitor.py --catalog my.json    # 用你自己的目录
python monitor.py --watch 3600         # 每小时跑一次
```

Windows 双击 `启动监控.bat`，有菜单。

---

## 输出长什么样

```
==============================================================
  Play 订阅目录监控报告
==============================================================
币种      HKD
商品数    5    offer 数 5

-- 漂移 --
  + 新增  g1.2tb.ai|monthly|12months_eft
  - 消失  g1.2tb|monthly|1month_eft

-- 风险指标 --
  oracle_gap             105.9    HIGH
  price_span             105.9    最高档/最低档
  cross_product_upgrade  yes      档位是否拆成独立商品
  trial_length_max       6.0      最长免费试用（月）
  free_phase_ratio       0.4      带免费入口的 offer 占比

-- 判读 --
  结构性缺口明显：一笔小额付款可换走全量权益
==============================================================
```

---

## 为什么不需要登录

offer 是服务端按账号下发的，没有本地缓存。所以拿真实 offerToken 确实需要登录。

但监控不需要 token，它需要的是**目录形状**：有哪些档位、价格如何分布、哪些带免费入口。这些从一份商品清单就能算出来，而清单可以来自：

- 之前一次采集的结果
- 同事导出的数据
- 公开定价页
- 自己的探针（有账号时）

**工具不应该绑在一个账号上。**

---

## 目录格式

编辑 `catalog.json`：

```json
{
  "currency": "HKD",
  "products": [
    {
      "id": "g1.2tb",
      "base_plan": "monthly",
      "offer_id": "1month_eft",
      "phases": [
        {"price": 0,  "period": "P1M", "cycles": 1},
        {"price": 79, "period": "P1M", "cycles": 0}
      ]
    }
  ]
}
```

| 字段 | 含义 |
|---|---|
| `price` | 整元金额 |
| `period` | ISO 8601 周期：`P1M` / `P6M` / `P12M` / `P1Y` |
| `cycles` | `1` 只收一次，`0` 循环 |
| `offer_id` 带 `eft` | 免费试用分支（extended free trial） |

---

## 核心指标：`oracle_gap`

```
oracle_gap = 目录价 / 后端能接受的最低实收价
```

它量的不是商品目录，是**后端的一个属性**：收到多少实付之后，后端就愿意发放全量权益。

| 数值 | 判读 |
|---|---|
| `< 5` | 健康：后端按实收金额对账 |
| `5 – 100` | 值得一看：部分对账 |
| `> 100` | 结构性缺口：小额付款可换全量权益 |

---

## 六个指标

| 指标 | 含义 |
|---|---|
| `offer_entropy` | 单个商品下最多几个 offer（越高配置越乱） |
| `free_phase_ratio` | 带免费入口的 offer 占比 |
| `trial_length_max` | 最长免费试用月数（跳板窗口） |
| `price_span` | 最高档 / 最低档 |
| `cross_product_upgrade` | 档位是否拆成独立商品（是则换档方式客户端自选） |
| `oracle_gap` | 目录价 / 最低可接受实收价 |

---

## 需要向后端确认的四件事

这三个数字只是警报。真正的问题要问写后端的那些人：

1. 权益发放看**实收金额**，还是只看订阅状态？
2. `recurringPrice` 有没有被当成营收？（它永远只是下次续订的挂牌价）
3. 宽限期是**照抄 `expiryTime`**，还是要求结清全款？（扣款失败时 Google 会把这个字段往后推）
4. 配额是否按实付金额缩放？

---

## 项目结构

```
monitor.py           主程序（离线监控）
offline_monitor.py   约定式目录转快照
play_offer_probe.py  快照比对引擎
catalog.json         你的商品目录
启动监控.bat          Windows 菜单启动器
SKILL.md             给 Agent 用的技能说明
```

---

## 边界

这个工具只读。它不下载商品、不提交订单、不碰支付方式。

如果你需要从真实设备采集 offer（需要账号），那是另一个流程，见 `SKILL.md` 的 Layer 1 Option B。

---

## License

MIT
