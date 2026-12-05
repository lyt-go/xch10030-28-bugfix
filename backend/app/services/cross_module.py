"""跨模块数据链路服务：提供文物修复保护档案系统各业务模块之间的关联查询与分析能力。

覆盖5条主链路：
- 主修复链路: artifact_register → damage_assess → material_analysis → restore_plan → restore_process → restore_accept
- 预防性保护链路: env_monitor → pest_control → artifact_register
- 展览管理链路: exhibit_plan → loan_out → transport_record → insurance_policy
- 数字化研究链路: digitize_project → artifact_register → research_pub
- 综合管理链路: skill_training + equipment_calib + standard_reg + annual_report
"""
from __future__ import annotations

from typing import Any

from app.services import linking
from app.store import store


def _rows(module: str) -> list[dict[str, Any]]:
    return list(store.rows(module))


def _count(module: str, status: str | None = None) -> int:
    rows = _rows(module)
    if status is not None:
        return sum(1 for r in rows if r.get("status") == status)
    return len(rows)


def _count_abnormal(module: str) -> int:
    rows = _rows(module)
    return sum(1 for r in rows if r.get("abnormal"))


# ── 主修复链路 ─────────────────────────────────────────────────────


def accept_accept_basis(accept_id: int) -> dict[str, Any]:
    """修复验收核对：按验收草稿选的工序，对照馆外签回的实施依据。

    只认实际属于该验收所在藏品的工序；被错列到别人名下、或正在更正归属的
    工序要单独列出来，不能当成通过验收的依据。能继续办理的工序给出与现场
    签章相连的回执。
    """
    accept = store.find("restore_accept", accept_id)
    if accept is None:
        return {"error": f"验收记录 {accept_id} 不存在或已归档"}

    all_plans = _rows("restore_plan")
    all_artifacts = _rows("artifact_register")
    processes = _rows("restore_process")

    resolved_plans = linking.resolve_plans(
        accept.get("关联方案"), all_plans, all_artifacts
    )
    artifact = None
    for candidate in all_artifacts:
        if any(linking.refers_to_artifact(
            plan.get("关联藏品"), candidate, all_artifacts) for plan in resolved_plans
        ):
            artifact = candidate
            break

    result: dict[str, Any] = {
        "accept_id": accept_id,
        "验收项目": accept.get("验收项目"),
        "验收标准": accept.get("验收标准"),
        "artifact": ({"id": artifact["id"], "藏品编号": artifact.get("藏品编号"),
                      "藏品名称": artifact.get("藏品名称")} if artifact else None),
        "工序依据": [],
        # 馆外签回清单里同时正确的本藏品工序和错列的别藏品工序，要分开列示。
        "可采用工序": [],
        "退回工序": [],
        "回执": [],
    }
    if artifact is None:
        result["error"] = "验收的关联方案没有落到任何藏品，无法核对实施依据"
        return result

    referenced = linking.referenced_processes(accept, processes)

    # 1) 验收草稿/验收项目里真正点到的工序，逐条核对实施依据。
    for process in referenced:
        item = {
            "id": process["id"], "操作步骤": process.get("操作步骤"),
            "关联方案": process.get("关联方案"), "status": process.get("status"),
            "归属更正": process.get("归属更正"),
        }
        if linking.is_under_reassign(process):
            item["原因"] = "实施登记正在受理归属更正，不作为本次有效验收依据"
            result["退回工序"].append(item)
        elif _belongs_here(process, artifact, all_plans, all_artifacts):
            item["依据"] = "实际属于本藏品方案的实施记录"
            result["工序依据"].append(item)
        else:
            item["原因"] = "该工序实际属于别的藏品方案，不能算作本次验收依据"
            result["退回工序"].append(item)

    # 2) 馆外签回的清单逐项核对：能对上本藏品实施记录的才算可采用。
    for item_text in linking.signed_external_items(accept):
        basis = [
            process for process in processes
            if linking.common_substring_len(item_text, process.get("操作步骤")) >= 4
            and not linking.is_under_reassign(process)
            and _belongs_here(process, artifact, all_plans, all_artifacts)
        ]
        entry = {"工序": item_text, "现场签章": accept.get("现场签章")}
        if basis:
            entry["实施编号"] = [process["id"] for process in basis]
            entry["依据"] = "馆外签章与现场实施记录一致"
            result["可采用工序"].append(entry)
        else:
            entry["原因"] = "馆外签回的项目在本藏品实施记录中无对应，需退回补办"
            # 现场签章与回执编号一并留痕，退回项也能查回。
            for receipt in linking.external_receipts(accept):
                if linking.text(receipt["工序"]) == item_text and receipt["来源"] == "馆外签回":
                    entry["来源"] = receipt["来源"]
                    entry["回执编号"] = receipt["回执编号"]
                    break
            result["退回工序"].append(entry)

    # 3) 现场签章/馆外签回/退回补办在记录里各自留痕：采用项出回执，其余归退回。
    adopted = {linking.text(item["工序"]) for item in result["可采用工序"]}
    adopted_receipts = [
        receipt for receipt in linking.external_receipts(accept)
        if linking.text(receipt["工序"]) in adopted
        and linking.text(receipt["来源"]) == "馆外签回"
    ]
    returned_receipts = [
        receipt for receipt in linking.external_receipts(accept)
        if not (linking.text(receipt["工序"]) in adopted
                and linking.text(receipt["来源"]) == "馆外签回")
    ]
    result["回执"] = adopted_receipts
    for receipt in returned_receipts:
        result["退回工序"].append(receipt)

    # 已确认旧验收：备注里回指的实施编号要按原单回查，历史与实际采用部分一并带出。
    audited: list[dict[str, Any]] = []
    for number in linking.implementation_numbers(accept.get("备注说明")):
        audit = _process_audit(number)
        audit["更正中"] = any(
            process.get("id") == number and linking.is_under_reassign(process)
            for process in processes
        )
        audited.append(audit)
    if audited:
        result["备注回查"] = audited

    result["summary"] = {
        "依据数量": len(result["工序依据"]),
        "可采用数量": len(result["可采用工序"]),
        "退回数量": len(result["退回工序"]),
        "回执数量": len(result["回执"]),
    }
    return result


def _process_audit(number: int) -> dict[str, Any]:
    """按实施编号回查原单，返回可核对的最小档案。"""
    process = linking.locate_process(number, _rows("restore_process"))
    if process is None:
        return {"实施编号": number, "找到": False}
    return {
        "实施编号": number,
        "找到": True,
        "操作步骤": process.get("操作步骤"),
        "关联方案": process.get("关联方案"),
        "操作人": process.get("操作人"),
        "操作日期": process.get("操作日期"),
        "status": process.get("status"),
    }


def _belongs_here(
    record: dict[str, Any],
    artifact: dict[str, Any],
    all_plans: list[dict[str, Any]],
    all_artifacts: list[dict[str, Any]],
) -> bool:
    """链路里的归属判断，统一走 linking.belongs_to_artifact。"""
    return linking.belongs_to_artifact(record, artifact, all_plans, all_artifacts)


def artifact_restore_chain(artifact_id: str | None = None) -> dict[str, Any]:
    """查询某件文物的完整修复链路：登记 → 病害评估 → 材料分析 → 修复方案 → 修复实施 → 修复验收。"""
    artifacts = _rows("artifact_register")
    if artifact_id:
        artifacts = [a for a in artifacts if str(a.get("id")) == artifact_id
                     or str(a.get("藏品编号")) == artifact_id]

    # 全量方案与实施记录只读一次，供下面的「共用关联判断」复用。
    all_plans = _rows("restore_plan")
    all_processes = _rows("restore_process")
    all_artifacts = _rows("artifact_register")

    result: dict[str, Any] = {"artifact_count": len(artifacts), "chains": []}

    for artifact in artifacts[:20]:  # 最多返回20个文物的链
        art_name = artifact.get("藏品名称", "")
        art_id = artifact.get("藏品编号", str(artifact.get("id", "")))
        chain: dict[str, Any] = {
            "artifact": {"id": artifact["id"], "藏品编号": art_id, "藏品名称": art_name,
                         "status": artifact.get("status")},
            "damage_assess": [],
            "material_analysis": [],
            "restore_plan": [],
            "restore_process": [],
            "restore_accept": [],
        }

        # 病害评估（通过 关联藏品 或 藏品编号 匹配）
        for row in _rows("damage_assess"):
            if linking.refers_to_artifact(row.get("关联藏品"), artifact, all_artifacts):
                chain["damage_assess"].append({
                    "id": row["id"], "病害类型": row.get("病害类型"),
                    "病害程度": row.get("病害程度"), "status": row.get("status"),
                })

        # 材料分析（通过 分析样品 字段匹配文物名称或编号）
        for row in _rows("material_analysis"):
            if linking.refers_to_artifact(row.get("分析样品"), artifact, all_artifacts):
                chain["material_analysis"].append({
                    "id": row["id"], "分析方法": row.get("分析方法"),
                    "成分结果": row.get("成分结果"), "status": row.get("status"),
                })

        # 修复方案：只认「关联藏品」确实指向本藏品的方案
        artifact_plans = linking.plans_for_artifact(artifact, all_plans, all_artifacts)
        for plan in artifact_plans:
            chain["restore_plan"].append({
                "id": plan["id"], "修复目标": plan.get("修复目标"),
                "修复工艺": plan.get("修复工艺"), "status": plan.get("status"),
            })

        seen_process: set[int] = set()

        # 修复实施：只认本藏品方案下的记录，按方案编号精确匹配，且每条只入链一次
        for row in all_processes:
            if not _belongs_here(row, artifact, all_plans, all_artifacts):
                continue
            row_id = row["id"]
            if row_id in seen_process:
                continue
            seen_process.add(row_id)
            chain["restore_process"].append({
                "id": row_id, "操作步骤": row.get("操作步骤"),
                "操作效果": row.get("操作效果"), "status": row.get("status"),
            })

        # 修复验收：同样只认本藏品方案下的验收；正在更正归属的记录不得计为有效验收
        seen_accept: set[int] = set()
        for row in _rows("restore_accept"):
            if not _belongs_here(row, artifact, all_plans, all_artifacts):
                continue
            row_id = row["id"]
            if row_id in seen_accept:
                continue
            seen_accept.add(row_id)
            item = {
                "id": row_id, "验收项目": row.get("验收项目"),
                "验收标准": row.get("验收标准"), "验收结果": row.get("验收结果"),
                "整改意见": row.get("整改意见"), "备注说明": row.get("备注说明"),
                "status": row.get("status"),
            }
            # 已确认旧验收的备注里若回指实施编号，要按原单回查，不能只留一个数字。
            numbers = linking.implementation_numbers(row.get("备注说明"))
            if numbers:
                item["备注实施编号"] = numbers
                item["回查实施"] = [
                    _process_audit(number) for number in numbers
                ]
            # 现场签章、馆外签回的采用项与退回补办项都要能查回，随验收一并带出。
            if any(row.get(k) for k in ("现场签章", "馆外签回采用项", "馆外退回补办项")):
                item["现场签章"] = row.get("现场签章")
                item["馆外签回采用项"] = linking.signed_external_items(row)
                item["馆外退回补办项"] = list(row.get("馆外退回补办项") or [])
                item["回执编号"] = row.get("回执编号")
                item["回执"] = linking.external_receipts(row)
            chain["restore_accept"].append(item)

        chain["summary"] = {
            "has_damage": len(chain["damage_assess"]) > 0,
            "has_analysis": len(chain["material_analysis"]) > 0,
            "has_plan": len(chain["restore_plan"]) > 0,
            "has_process": len(chain["restore_process"]) > 0,
            "has_accept": len(chain["restore_accept"]) > 0,
            "stage_count": sum(1 for k in ["damage_assess", "material_analysis", "restore_plan",
                                           "restore_process", "restore_accept"] if len(chain[k]) > 0),
        }
        result["chains"].append(chain)

    result["total_chains"] = len(result["chains"])
    return result


def restore_pipeline_status() -> dict[str, Any]:
    """修复管线全景：从登记到验收的整体统计。"""
    accepts = _rows("restore_accept")
    valid_accepts = [row for row in accepts if linking.is_valid_accept(row)]
    return {
        "artifact_register": _count("artifact_register"),
        "artifact_repairing": _count("artifact_register", "修复中"),
        "artifact_loaned": _count("artifact_register", "借出"),
        "damage_assess": _count("damage_assess"),
        "damage_pending": _count("damage_assess", "待评估"),
        "damage_done": _count("damage_assess", "已评估"),
        "material_analysis": _count("material_analysis"),
        "analysis_done": _count("material_analysis", "已完成"),
        "restore_plan": _count("restore_plan"),
        "plan_running": _count("restore_plan", "执行中"),
        "plan_done": _count("restore_plan", "已完结"),
        "restore_process": _count("restore_process"),
        "process_done": _count("restore_process", "已完成"),
        "restore_accept": len(accepts),
        # 只有归属落定、签章齐全的验收才算进有效结果，更正中的记录不计入。
        "accept_valid": len(valid_accepts),
        "accept_pass": sum(1 for row in valid_accepts if row.get("status") == "通过"),
        "accept_fix": sum(1 for row in valid_accepts if row.get("status") == "需整改"),
        "accept_reassign": len(accepts) - len(valid_accepts),
    }


# ── 预防性保护链路 ───────────────────────────────────────────────


def preventive_protection_chain(area: str | None = None) -> dict[str, Any]:
    """预防性保护链路：环境监控 → 虫霉防治 → 对受影响文物的预警。"""
    result: dict[str, Any] = {
        "env_monitor": [],
        "pest_control": [],
        "affected_artifacts": [],
        "alerts": [],
    }

    env_rows = _rows("env_monitor")
    if area:
        env_rows = [r for r in env_rows if area in str(r.get("监测区域", ""))]
    for r in env_rows:
        result["env_monitor"].append({
            "id": r["id"], "监测区域": r.get("监测区域"),
            "温度": r.get("温度"), "湿度": r.get("湿度"),
            "光照": r.get("光照"), "status": r.get("status"),
            "abnormal": r.get("abnormal"),
        })

    pest_rows = _rows("pest_control")
    if area:
        pest_rows = [r for r in pest_rows if area in str(r.get("监测区域", ""))]
    for r in pest_rows:
        result["pest_control"].append({
            "id": r["id"], "监测区域": r.get("监测区域"),
            "虫害种类": r.get("虫害种类"), "status": r.get("status"),
            "abnormal": r.get("abnormal"),
        })

    # 分析预警：环境超标或虫霉异常的记录
    env_danger = [r for r in env_rows if r.get("status") == "超出标准"]
    pest_danger = [r for r in pest_rows if r.get("status") == "发现异常"]
    if env_danger:
        result["alerts"].append({
            "type": "环境超标",
            "count": len(env_danger),
            "regions": sorted(set(r.get("监测区域", "") for r in env_danger)),
            "advice": "建议立即调控温湿度，检查对应库房文物状态",
        })
    if pest_danger:
        result["alerts"].append({
            "type": "虫霉异常",
            "count": len(pest_danger),
            "regions": sorted(set(r.get("监测区域", "") for r in pest_danger)),
            "advice": "建议立即隔离处理，对邻近文物进行检查",
        })

    result["summary"] = {
        "env_total": len(env_rows),
        "env_abnormal": sum(1 for r in env_rows if r.get("abnormal")),
        "pest_total": len(pest_rows),
        "pest_abnormal": sum(1 for r in pest_rows if r.get("abnormal")),
        "alert_count": len(result["alerts"]),
    }
    return result


# ── 展览管理链路 ───────────────────────────────────────────────────


def exhibition_chain(exhibit_name: str | None = None) -> dict[str, Any]:
    """展览管理链路：展览筹划 → 外借 → 运输 → 保险。"""
    result: dict[str, Any] = {
        "exhibits": [],
        "chains": [],
    }

    plans = _rows("exhibit_plan")
    if exhibit_name:
        plans = [p for p in plans if exhibit_name in str(p.get("展览名称", ""))]

    for plan in plans[:20]:
        plan_name = plan.get("展览名称", "")
        chain_data: dict[str, Any] = {
            "exhibit": {"id": plan["id"], "展览名称": plan_name,
                        "展览主题": plan.get("展览主题"), "status": plan.get("status")},
            "loans": [],
            "transports": [],
            "insurances": [],
        }
        plan_id = plan["id"]

        # 外借（通过借展项目 或 名称匹配）
        for row in _rows("loan_out"):
            ref = row.get("借展项目", "")
            if plan_name in ref or str(plan_id) in ref:
                chain_data["loans"].append({
                    "id": row["id"], "藏品编号": row.get("藏品编号"),
                    "借用单位": row.get("借用单位"), "status": row.get("status"),
                })

        # 运输（通过运输任务 或 文物清单匹配）
        for row in _rows("transport_record"):
            task = row.get("运输任务", "")
            items_list = row.get("文物清单", "")
            if plan_name in task or plan_name in items_list:
                chain_data["transports"].append({
                    "id": row["id"], "运输方式": row.get("运输方式"),
                    "承运单位": row.get("承运单位"), "status": row.get("status"),
                })

        # 保险（通过关联文物 匹配外借藏品编号）
        for row in _rows("insurance_policy"):
            ref = row.get("关联文物", "")
            for loan in chain_data["loans"]:
                if loan["藏品编号"] in ref:
                    chain_data["insurances"].append({
                        "id": row["id"], "保险公司": row.get("保险公司"),
                        "保险金额": row.get("保险金额"), "status": row.get("status"),
                    })
                    break
            if not any(loan["藏品编号"] in ref for loan in chain_data["loans"]) and plan_name in ref:
                chain_data["insurances"].append({
                    "id": row["id"], "保险公司": row.get("保险公司"),
                    "保险金额": row.get("保险金额"), "status": row.get("status"),
                })

        chain_data["summary"] = {
            "loan_count": len(chain_data["loans"]),
            "transport_count": len(chain_data["transports"]),
            "insurance_count": len(chain_data["insurances"]),
            "total_linked": len(chain_data["loans"]) + len(chain_data["transports"]) + len(chain_data["insurances"]),
        }
        result["chains"].append(chain_data)

    result["total_exhibits"] = len(plans)
    result["total_chains"] = len(result["chains"])
    return result


# ── 数字化研究链路 ───────────────────────────────────────────────


def digitization_research_chain(artifact_id: str | None = None) -> dict[str, Any]:
    """数字化研究链路：数字化项目 → 文物 → 学术成果。"""
    result: dict[str, Any] = {
        "digitize_count": 0,
        "research_count": 0,
        "chains": [],
    }

    digi_rows = _rows("digitize_project")
    if artifact_id:
        digi_rows = [d for d in digi_rows if artifact_id in str(d.get("关联藏品", ""))]

    result["digitize_count"] = len(digi_rows)

    art_by_name: dict[str, dict[str, Any]] = {}
    for a in _rows("artifact_register"):
        key = a.get("藏品名称", "") or a.get("藏品编号", "")
        if key:
            art_by_name.setdefault(key, a)

    research_by_art: dict[str, list[dict[str, Any]]] = {}
    for r in _rows("research_pub"):
        ref = r.get("关联文物", "")
        for key in art_by_name:
            if key in ref:
                research_by_art.setdefault(key, []).append({
                    "id": r["id"], "成果标题": r.get("成果标题"),
                    "研究领域": r.get("研究领域"), "发表刊物": r.get("发表刊物"),
                    "status": r.get("status"),
                })
                break

    for digi in digi_rows[:20]:
        ref = digi.get("关联藏品", "")
        artifact = None
        for key, art in art_by_name.items():
            if key in ref:
                artifact = art
                break

        chain_data: dict[str, Any] = {
            "digitize": {"id": digi["id"], "采集方式": digi.get("采集方式"),
                         "数据格式": digi.get("数据格式"), "status": digi.get("status")},
            "artifact": {"id": artifact["id"] if artifact else "?", "藏品名称": artifact.get("藏品名称", ref) if artifact else ref,
                         "藏品编号": artifact.get("藏品编号", "?") if artifact else "?"} if artifact else None,
            "research": [],
        }

        # 查找关联学术成果
        if artifact:
            art_name = artifact.get("藏品名称", "")
            art_code = artifact.get("藏品编号", "")
            for r in _rows("research_pub"):
                r_ref = r.get("关联文物", "")
                if art_name in r_ref or art_code in r_ref:
                    chain_data["research"].append({
                        "id": r["id"], "成果标题": r.get("成果标题"),
                        "研究领域": r.get("研究领域"), "status": r.get("status"),
                    })

        chain_data["has_research"] = len(chain_data["research"]) > 0
        result["chains"].append(chain_data)

    result["research_count"] = len(_rows("research_pub"))
    result["total_chains"] = len(result["chains"])
    return result


# ── 综合管理链路 ──────────────────────────────────────────────────


def management_aggregate(year: str | None = None) -> dict[str, Any]:
    """综合管理看板：培训、设备校准、标准、年报的聚合统计。"""
    training = _rows("skill_training")
    equipments = _rows("equipment_calib")
    standards = _rows("standard_reg")
    reports = _rows("annual_report")
    if year:
        reports = [r for r in reports if year in str(r.get("报告年份", ""))]

    result: dict[str, Any] = {
        "skill_training": {
            "total": len(training),
            "in_progress": sum(1 for r in training if r.get("status") == "培训中"),
            "completed": sum(1 for r in training if r.get("status") == "已完成"),
            "passed": sum(1 for r in training if r.get("status") == "考核通过"),
            "need_retrain": sum(1 for r in training if r.get("status") == "需补训"),
            "abnormal": _count_abnormal("skill_training"),
            "recent": [{"id": t["id"], "培训主题": t.get("培训主题"), "培训日期": t.get("培训日期"),
                        "考核结果": t.get("考核结果")} for t in training[-3:]],
        },
        "equipment_calib": {
            "total": len(equipments),
            "qualified": sum(1 for r in equipments if r.get("status") == "合格"),
            "unqualified": sum(1 for r in equipments if r.get("status") == "不合格"),
            "pending": sum(1 for r in equipments if r.get("status") == "待校准"),
            "abnormal": _count_abnormal("equipment_calib"),
            "recent": [{"id": e["id"], "设备名称": e.get("设备名称"), "校准结果": e.get("校准结果"),
                        "校准日期": e.get("校准日期")} for e in equipments[-3:]],
        },
        "standard_reg": {
            "total": len(standards),
            "current": sum(1 for r in standards if r.get("status") == "现行"),
            "upcoming": sum(1 for r in standards if r.get("status") == "即将实施"),
            "repealed": sum(1 for r in standards if r.get("status") == "已废止"),
            "abnormal": _count_abnormal("standard_reg"),
        },
        "annual_report": {
            "total": len(reports),
            "published": sum(1 for r in reports if r.get("status") == "已发布"),
            "draft": sum(1 for r in reports if r.get("status") == "编制中"),
            "archived": sum(1 for r in reports if r.get("status") == "已存档"),
            "abnormal": _count_abnormal("annual_report"),
            "recent": [{"id": rpt["id"], "报告年份": rpt.get("报告年份"), "保护项目": rpt.get("保护项目"),
                        "取得成果": rpt.get("取得成果")} for rpt in reports[-3:]],
        },
    }

    result["summary"] = {
        "total_training": result["skill_training"]["total"],
        "total_equipment": result["equipment_calib"]["total"],
        "total_standards": result["standard_reg"]["total"],
        "total_reports": result["annual_report"]["total"],
        "total_abnormal": (result["skill_training"]["abnormal"] + result["equipment_calib"]["abnormal"]
                           + result["standard_reg"]["abnormal"] + result["annual_report"]["abnormal"]),
    }
    return result


# ── 全系统健康检查 ────────────────────────────────────────────────


def system_health_panel() -> dict[str, Any]:
    """全系统健康面板：所有模块的状态聚合。"""
    module_names = store.module_names()
    panel: dict[str, Any] = {"modules": {}, "summary": {}}
    for name in module_names:
        rows = _rows(name)
        by_status = {}
        for r in rows:
            s = r.get("status", "未知")
            by_status[s] = by_status.get(s, 0) + 1
        panel["modules"][name] = {
            "total": len(rows),
            "pending": sum(1 for r in rows if r.get("pending")),
            "abnormal": sum(1 for r in rows if r.get("abnormal")),
            "by_status": by_status,
        }
    panel["summary"] = {
        "total_modules": len(module_names),
        "total_records": sum(v["total"] for v in panel["modules"].values()),
        "total_pending": sum(v["pending"] for v in panel["modules"].values()),
        "total_abnormal": sum(v["abnormal"] for v in panel["modules"].values()),
    }
    return panel


# ── 统计数据队列（各模块可读取其他模块的业务对象）─────────────────


def cross_snapshot() -> dict[str, Any]:
    """供前端仪表板使用的全局跨模块快照。"""
    sn: dict[str, Any] = {}
    for name in store.module_names():
        rows = _rows(name)
        by_status = {}
        for r in rows:
            s = r.get("status", "")
            by_status[s] = by_status.get(s, 0) + 1
        sn[name] = {"total": len(rows), "by_status": by_status,
                     "abnormal": sum(1 for r in rows if r.get("abnormal"))}
    return sn