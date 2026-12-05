"""跨模块关联判断的共用实现。

修复实施、修复验收等下游记录都靠「关联方案」文本挂到方案上。以前的做法是把
下游记录**自己的 id** 拿去和方案文本做子串匹配（``str(row["id"]) in ref``），
于是 ``备注`` 或方案文字里只要出现同样的数字（例如「屏风方案6」），这条记录
就会被挂到所有藏品链路上；匹配失败时又按藏品名称回退，进一步把不同藏品的
工序、验收依据混在一起。

本模块提供唯一的关联判断：先按藏品把方案收进来，再只认方案编号（按独立数字
Token，避免 2026 之类的年份误命中）和方案关联的藏品名称。下游记录只有在真正
命中本藏品的方案时才会入链，且同一记录只入链一次。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

# 独立的数字 Token：前后不能再接数字，避免「2026」被拆成「6」误中方案 6。
_NUMBER_TOKEN = re.compile(r"(?<!\d)\d+(?!\d)")

# 备注里对实施记录的回指，例如「原先采用的实施编号6」「实施记录编号 6」。
_IMPLEMENTATION_REF = re.compile(r"实施(?:记录|工序|步骤)?编号\s*[:：]?\s*(\d+)")


def text(value: Any) -> str:
    return str(value or "")


def number_tokens(value: Any) -> set[str]:
    """取出文本中独立的数字 Token（方案编号只认这些，不做裸子串匹配）。"""
    return set(_NUMBER_TOKEN.findall(text(value)))


def _artifact_code(artifact: dict[str, Any]) -> str:
    return text(artifact.get("藏品编号"))


def _artifact_name(artifact: dict[str, Any]) -> str:
    return text(artifact.get("藏品名称"))


def _code_in_ref(ref: str, code: str) -> bool:
    if not ref or not code:
        return False
    # 藏品编号自带连字符，用边界避免 ARTI-0001 命中 ARTI-00011。
    return re.search(
        rf"(?<![A-Za-z0-9-]){re.escape(code)}(?![A-Za-z0-9-])", ref
    ) is not None


def refers_to_artifact(
    ref: Any,
    artifact: dict[str, Any],
    artifacts: Iterable[dict[str, Any]],
) -> bool:
    """判断一段文本（关联藏品、分析样品、方案名等）是否指向指定藏品。

    藏品编号按 Token 匹配；藏品名称按文本包含匹配，但如果同时命中多个藏品名称，
    只认最长的那个，避免「屏风」这类短名把「紫檀木雕花屏风」抢走。
    """
    ref = text(ref)
    if not ref:
        return False
    code = _artifact_code(artifact)
    if _code_in_ref(ref, code):
        return True

    name = _artifact_name(artifact)
    names = [_artifact_name(a) for a in artifacts]
    hits = [n for n in names if n and n in ref]
    if not hits:
        return False
    # 只有最具体的（最长的）藏品名称才是这条引用真正指向的藏品。
    return max(hits, key=len) == name


def plans_for_artifact(
    artifact: dict[str, Any],
    plans: Iterable[dict[str, Any]],
    artifacts: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    """只取「关联藏品」确实指向该藏品的方案。"""
    artifacts = list(artifacts)
    return [
        plan for plan in plans
        if refers_to_artifact(plan.get("关联藏品"), artifact, artifacts)
    ]


def resolve_plans(
    ref: Any,
    all_plans: Iterable[dict[str, Any]],
    artifacts: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    """把「关联方案」文本解析成全量方案里真正被指到的方案。

    方案编号按独立数字 Token 认，方案文字里的藏品名称也算。解析结果不受
    本藏品范围影响，所以「屏风方案6」一定落在屏风方案上，而不会因为当前藏品
    的方案集合里恰好也有编号 6 就被抢走。
    """
    ref = text(ref)
    artifacts = list(artifacts)
    if not ref:
        return []
    tokens = number_tokens(ref)
    resolved: list[dict[str, Any]] = []
    for plan in all_plans:
        plan_id = str(plan.get("id", ""))
        plan_artifact = text(plan.get("关联藏品"))
        if plan_id and plan_id in tokens:
            resolved.append(plan)
            continue
        if plan_artifact and (
            plan_artifact in ref
            or refers_to_artifact(ref, {"藏品名称": plan_artifact}, artifacts)
        ):
            resolved.append(plan)
    return resolved


def implementation_numbers(remark: Any) -> list[int]:
    """从备注中取出被回指的实施编号。"""
    return [int(n) for n in _IMPLEMENTATION_REF.findall(text(remark))]


def locate_process(number: int, processes: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    """按实施编号（实施记录 id）回查原单。"""
    for row in processes:
        try:
            if int(row.get("id", -1)) == number:
                return row
        except (TypeError, ValueError):
            continue
    return None


def process_under_reassign(processes: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """列出仍处于归属更正处理中的实施记录。"""
    return [row for row in processes if is_under_reassign(row)]


def common_substring_len(left: str, right: str) -> int:
    """两段中文描述的最长公共子串长度，用于判断是否指向同一道工序。"""
    left = text(left)
    right = text(right)
    if not left or not right:
        return 0
    if left in right:
        return len(left)
    if right in left:
        return len(right)
    best = 0
    for i in range(len(left)):
        for j in range(len(right)):
            length = 0
            while (i + length < len(left) and j + length < len(right)
                   and left[i + length] == right[j + length]):
                length += 1
            best = max(best, length)
    return best


def refers_to_process(accept: dict[str, Any], process: dict[str, Any]) -> bool:
    """验收里写到的工序，是否就是这条实施记录。

    先认结构化的「实施编号」，再按验收项目等文字与操作步骤的重合程度判断。
    """
    number = accept.get("实施编号")
    if number not in (None, "", []):
        try:
            if int(number) == int(process.get("id", -1)):
                return True
        except (TypeError, ValueError):
            pass

    step = text(process.get("操作步骤"))
    if not step:
        return False
    refs = [
        text(accept.get(field))
        for field in ("验收项目", "验收工序", "验收结果", "整改意见", "备注说明")
    ]
    return any(common_substring_len(step, ref) >= 4 for ref in refs)


def referenced_processes(
    record: dict[str, Any],
    processes: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    """找出验收记录点到的实施记录，用于核对实施依据、发现归属冲突。"""
    return [process for process in processes if refers_to_process(record, process)]


def process_belongs_to_artifact(
    process: dict[str, Any],
    artifact: dict[str, Any],
    plans: Iterable[dict[str, Any]],
    artifacts: Iterable[dict[str, Any]],
) -> bool:
    """判断一条实施记录是否实际属于该藏品的方案。"""
    return bool(matching_plans(process.get("关联方案"), artifact, plans, artifacts))


# 归属更正流程的标记字段：处理中的记录暂不作为有效依据。
PENDING_REASSIGN_FIELD = "归属更正"

# 走完更正流程后，记录才重新回到某一藏品的有效档案。
_RESOLVED_REASSIGN_VALUES = {"已完成", "已确认"}


def is_under_reassign(record: dict[str, Any]) -> bool:
    """记录是否仍处于归属更正处理中（含等待馆外签章收回、重交原申请）。"""
    return text(record.get(PENDING_REASSIGN_FIELD)).strip() not in ("", *_RESOLVED_REASSIGN_VALUES)


def is_valid_accept(record: dict[str, Any]) -> bool:
    """验收记录是否可作为有效验收依据。

    归属更正处理中的记录只代表待核对的申请，不能计入有效验收；馆外签回的
    纸件也必须先走完收回签章、重交申请，才恢复为有效依据。
    """
    return not is_under_reassign(record)


def belongs_to_artifact(
    record: dict[str, Any],
    artifact: dict[str, Any],
    all_plans: Iterable[dict[str, Any]],
    all_artifacts: Iterable[dict[str, Any]],
) -> bool:
    """一条修复实施/验收记录是否实际属于该藏品的方案。

    这是全系统唯一的归属判断：先把「关联方案」在全量方案里解析成它真正
    指向的方案，再看方案的「关联藏品」是否就是本藏品。绝不拿记录自身的 id
    去当方案编号做子串匹配，避免备注里偶然出现的数字把记录挂到别人名下。
    正在更正归属的记录在落定前不并入任何一侧的有效档案。
    """
    if is_under_reassign(record):
        return False
    resolved = resolve_plans(record.get("关联方案"), all_plans, all_artifacts)
    if resolved:
        return any(
            refers_to_artifact(plan.get("关联藏品"), artifact, all_artifacts)
            for plan in resolved
        )
    # 没写方案名、直接写了本藏品编号/名称的记录，按本藏品归档。
    return refers_to_artifact(record.get("关联方案"), artifact, all_artifacts)


def plans_for_record(
    record: dict[str, Any],
    all_plans: Iterable[dict[str, Any]],
    all_artifacts: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    """记录真正落在哪些方案上（供生成验收依据清单）。"""
    return resolve_plans(record.get("关联方案"), all_plans, all_artifacts)


def signed_external_items(record: dict[str, Any]) -> list[str]:
    """馆外签回、经核对后可继续办理的工序（现场签章与实际采用部分均已留痕）。"""
    items = record.get("馆外签回采用项") or []
    if isinstance(items, str):
        items = [part.strip() for part in re.split(r"[、,，;；]", items) if part.strip()]
    return [text(item) for item in items if text(item).strip()]


def external_receipts(record: dict[str, Any]) -> list[dict[str, Any]]:
    """把现场签章回执与馆外签回的采用项/补办项连起来。

    已确认旧单若在备注里回指原实施编号，回执上也标出该号，保证馆外原号能查回。
    """
    receipts: list[dict[str, Any]] = []
    seal = text(record.get("现场签章"))
    numbers = implementation_numbers(record.get("备注说明"))
    adopted = signed_external_items(record)
    for item in adopted:
        receipt = {
            "现场签章": seal,
            "工序": item,
            "来源": "馆外签回",
            "回执编号": text(record.get("回执编号")),
        }
        if numbers:
            receipt["原实施编号"] = numbers[0]
        receipts.append(receipt)
    for item in record.get("馆外退回补办项") or []:
        receipt = {
            "现场签章": seal,
            "工序": text(item),
            "来源": "退回补办",
            "回执编号": text(record.get("回执编号")),
        }
        if numbers:
            receipt["原实施编号"] = numbers[0]
        receipts.append(receipt)
    return receipts
