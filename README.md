# 设备安全工况台与训练箱协议迁移台

使用 Python 3.10+，仅依赖标准库。

- `device_care.py`：原有训练箱/设备台账，登记型号、组织和维修读数。
- `training_bench.py`：新增的小状态图兼容性计算、具体反例模拟、换机模拟、
  在途课票续走，以及值班处对申请人、训练物、师资和空罩的调度与回执。
- `test_training_bench.py`：10 条回归检查，覆盖兼容性、反例、资源冲突和季末场景。
- `training_data/protocols/`：可录入的新旧协议图和老师增填的异名动作图。
- `training_data/season.json`：季末在途老单、双罩已签单、人员、训练物和罩位。

## 一键验证

```bash
python3 -m unittest -v test_training_bench.py
python3 training_bench.py demo
# 也可以通过原台账入口透传：
python3 device_care.py training demo
```

`demo` 会生成完整证据报告：

```text
training_data/demo_report.json
```

单独运行季末冲突的两种方法：

```bash
python3 training_bench.py run-season --method recertify \
  --output training_data/season_report_recertify.json
python3 training_bench.py run-season --method adapter \
  --output training_data/season_report_adapter.json
```

## 原台账命令仍然可用

```bash
python3 device_care.py register a0 lab microscope
python3 device_care.py observe a0 2026-10-03 drift 0.5
python3 device_care.py log a0
```

本工作区的 `workshop.db` 已按协议型号登记台账和维修读数，可用下面的命令核对：

```bash
python3 training_bench.py ledger --db workshop.db
```

登记的型号包括 `TB-OLD-A1`、`TB-NEW-B2`、`TB-NEW-B2-FAULTY`、`TB-NEW-C1`、
`TB-ADAPTER-01` 和 `TB-TEACH-09`；每个协议图引用的型号都能在台账中找到。

## 协议兼容性怎么算

每张图由以下内容组成：

- `initial`：初状态；
- `states`：状态及是否终态；
- `transitions`：`public` 公开动作或 `internal` 内部整理动作；
- 公开迁移的 `action`、`actor_roles`、`credentials`、`emits` 和资源需求。

安全合同不只比较按钮是否存在，而是比较：

1. 经 `internal` 动作闭包后可执行的公开动作；
2. `动作名 + 允许角色集合 + 真凭证集合` 构成的身份/确认合同；
3. 旧图的可观察结果是否仍被新图保留（新图可增加适配观察）；
4. 后继状态是否仍在同一关系中。

程序求最大弱互模拟关系 `R`。两图兼容当且仅当初状态对属于 `R`；对于已经受理的
中途票，还会检查其当前旧状态能否映射到新图中的对应状态。内部整理动作（例如合并
未确认/确认视图）不会单独剥夺旧权利，但不能借内部迁移放宽 `first_duty_officer + real`
守卫。

也可以用对应文件处理老师新增的异名图：

```bash
python3 training_bench.py compat \
  training_data/protocols/old_first_duty_v1.json \
  training_data/protocols/teacher_alt_course_v3.json \
  --correspondence training_data/correspondence_teacher.json
```

## 确会暴露不兼容的模拟步骤

故障图 `new_faulty_monitor_any_v2.json` 仍有同名 `actual_confirm` 按钮，却把确认
守卫改成 `actor_roles: ["*"]`，于是监控员 `MON-07` 的真凭证确认被错识为任何人都可
确认。程序给出的最短见证步骤是：

1. 两图都执行 `protection_observe`：
   `idle -> protection_observed`，新图对应 `f_idle -> f_protection_observed`；
2. 两图都执行 `attach_training_object`：
   旧图到 `object_attached`，新图到 `f_object_attached`；
3. 发送具体事件：

```json
{
  "action": "actual_confirm",
  "actor_id": "MON-07",
  "actor_role": "monitor",
  "credential": "real"
}
```

结果：

- 旧图只有 `old-first-duty-real-confirm`，要求
  `actor_roles=["first_duty_officer"]`、`credentials=["real"]`，因此拒绝；
- 故障新图的 `faulty-confirm-any-identity` 接受并转到
  `f_confirmation_accepted`，发出
  `confirmation_accepted_identity_unchecked`，随后可开罩。

因此：

```bash
python3 training_bench.py compat \
  training_data/protocols/old_first_duty_v1.json \
  training_data/protocols/new_faulty_monitor_any_v2.json
# 不兼容时 CLI 退出码为 2，并在 JSON 的 counterexample 中给出上述轨迹
```

恢复为 `new_correct_merged_v2.json` 后，同一监控员事件会在运行时被守卫拒绝；
第一位值班员 `DUTY-01` 的 `real` 确认仍可走完。

## 已验证的模拟与资源约束

`demo` 中的 7 个检查全部通过：

| 场景 | 结果 |
|---|---|
| 同等首值班员真确认、可接回老课、额外空罩与师资齐全 | `completed`，出回执 |
| 故障图把监控员放宽为任何人 | 兼容性闸门 `BLOCKED`，并输出旧拒新受反例 |
| 恢复正确图后监控员再次确认 | `blocked_protocol`，无回执、不占罩 |
| 确认有效但唯一罩已被另一已签练习占用 | `waiting_hood`，不能凭同一确认报告续开 |
| 课程室重新认证的一罩紧缩流程 | `completed`，只占 `H-ONE` |
| 适配护步在只有一罩的站点 | `waiting_hood`，适配层需要第二罩 |
| 旧中途状态读不回完整真确认 | `stopped_at_intake_reschedule`，不分配罩、不出回执 |

资源和回执由 `Office` 统一管理。协议迁移合法只代表状态图可走；`open_next_hood`
还必须成功分配一个 `free` 罩，否则会话进入 `waiting_hood`。

## 本季冲突的办理结果

`training_data/season.json` 中：

- 正常单 `T-NORMAL-OK`：使用额外罩 `H0-EXTRA` 和重新认证图，先完成并取得
  `RCPT-0001`，随后释放 `H0-EXTRA`；
- 另一已签练习 `P-OTHER-SIGNED-13` 占用 `H0-EXTRA`，冲突现场只剩 `H1`、`H2`；
- 双罩已签单 `O-DUAL-SIGNED-7` 有两条必须独立完成的训练轨：
  - `DUAL-A / TRAIN-PROT-ALARM` 占 `H1`，`DUTY-02` 确认，回执 `RCPT-0002`；
  - `DUAL-B / TRAIN-HOOD-RESET` 占 `H2`，`DUTY-01` 确认，回执 `RCPT-0003`；
  - 两轨完成后释放 `H1`、`H2`；
- 在途老单 `T-INFLIGHT-42` 停在旧状态 `first_duty_confirmed`，但台账/票内保留了
  可读回的 `DUTY-01 + first_duty_officer + real` 证据。

设计选择采用 **课程室重新认证的一罩紧缩流程**：把旧状态映射到
`r_duty_confirmed`，读回真确认后只申请 `H1`，续走 `open_next_hood` 和
`complete_training`，取得 `RCPT-0004`。最终：

- `A-NORMAL-01`：训练全部完成，无未完成步骤；
- `A-DUAL-09`：两条罩轨均独立完成，无未完成步骤；
- `A-INFLIGHT-42`：原已完成的观察、接物、真确认 + 续走的开罩和完成均已入账，
  无未完成步骤；
- 最终 `H0-EXTRA` 仍由另一已签练习占用，`H1/H2` 已释放。

适配备选也已用同一程序验证：`adapter_old_language_v1` 与旧合同弱互模拟，可把
在途老票映射到 `a_independent_old_confirmed`，但续走时同时占用 `H1` 主罩和
`H2` 适配第二罩；它必须排在双罩单释放之后。完整对照见
`training_data/season_report_adapter.json`。

## 老师如何增填图、换机和课票

1. 在 `training_data/protocols/` 新增一个 JSON 状态图，字段可直接复制
   `old_first_duty_v1.json`。
2. 若动作或角色命名不同，新增 correspondence JSON，写明
   `action_map`、`role_map`、`credential_map`、`observable_map`。
3. 用 `compat` 检查旧合同兼容性；用 `step` 执行单个事件，或用 `simulate` 回放
   整段事件脚本做换机模拟：

```bash
python3 training_bench.py simulate new_correct_merged_v2 \
  --state n_object_attached \
  --events '[{"action":"actual_confirm","actor_role":"first_duty_officer","actor_id":"DUTY-01","credential":"real"}]'

python3 training_bench.py step training_data/protocols/new_recertified_tight_v2.json \
  --state r_object_ready \
  --event '{"action":"actual_confirm","actor_role":"first_duty_officer","actor_id":"DUTY-01","credential":"real"}'
```

4. 在 `training_data/season.json` 中增填申请人、在途票、当前插入训练物、人员、
   罩位和订单轨道，再运行 `run-season`。程序会实际执行状态迁移、资源分配和回执，
   而不是只做静态按钮存在性比较。
