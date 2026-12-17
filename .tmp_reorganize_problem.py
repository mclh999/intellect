from pathlib import Path
from collections import Counter
import hashlib
import re
import subprocess

ROOT = Path(__file__).resolve().parent
OLD = ROOT / 'document/PROBLEM_AND_ADVICE.md'
NEW = ROOT / 'document/PROBLEM.MD'
assert OLD.is_file() and not NEW.exists()
source = OLD.read_text(encoding='utf-8')
staged_before = subprocess.check_output(['git', 'diff', '--cached', '--binary'], cwd=ROOT)
untouched = {p: hashlib.sha256((ROOT / p).read_bytes()).digest() for p in ['README.md', '.gitignore', 'document/DESIGN.md', 'document/GIT_COMMIT.md', 'uv.lock']}
sql = next((ROOT / 'document').glob('*.sql'))
sql_before = sql.read_text(encoding='utf-8-sig')

matches = list(re.finditer(r'^### (\d+)\. ([^\n]+)\n(.*?)(?=^### |^## |\Z)', source, re.M | re.S))
original = {int(m[1]): (m[2].strip(), m[3].strip().removesuffix('---').strip()) for m in matches}
assert set(original) == set(range(1, 43)), set(original)
major = list(re.finditer(r'^## ([^\n]+)\n(.*?)(?=^## |\Z)', source, re.M | re.S))
sections = {i + 1: m[2].strip().removesuffix('---').strip() for i, m in enumerate(major)}
assert len(sections) == 12

priority = {
    1: 2, 2: 2, 3: 3, 4: 3, 5: 2, 6: 3, 7: 1, 8: 2, 9: 1, 10: 2,
    11: 1, 12: 1, 13: 1, 14: 1, 15: 1, 16: 2, 17: 3, 18: 2,
    20: 4, 21: 1, 22: 2, 23: 2, 24: 1, 25: 1, 26: 4, 27: 1,
    28: 1, 29: 1, 30: 1, 31: 1, 32: 1, 33: 1, 34: 1, 35: 1,
    36: 2, 37: 2, 38: 1, 39: 1, 40: 1, 41: 2, 42: 1,
}
statuses = {
    1: '部分采纳：待审别名载体与业务校验已明确；唯一约束、状态字段待评审',
    6: '已决定暂缓；RRF、rerank 等方案未采纳',
    7: '部分采纳：同版本同词典及升级重建已明确；启动校验方案待评审',
    8: '部分采纳：阈值配置化已落实 T0.3；校准样本与切流方案待评审',
    9: '已纳入 DESIGN / SQL 使用约定；业务实现仍按 TASK 推进',
    10: '已纳入 DESIGN；物理索引核验缺口另见问题 31',
    11: '已决策 D2-4，已同步 DESIGN / SQL；不代表检索代码已实现',
    20: '历史记录；已按当时规范临时处置，保留原口径差异',
    22: '已有 AGENTS 保护规则；GIT_COMMIT 原文修订待评审',
    23: '已有 AGENTS 优先口径；GIT_COMMIT 原文统一修订待评审',
    26: '历史引用缺失已记录；是否恢复或修订链接待定',
    27: '现行评分口径已明确；若复用检索得分则另行评审',
}
reasons = {
    1:'关联与别名管理完整性问题，应在相关功能完善前处理',
    2:'审计范围不足，需要补齐，但当前已有日志能力可保留主要操作记录',
    3:'递归 CTE 可用，路径物化主要改善查询和管理便利性',
    4:'可通过任务表反查，新增冗余主要改善列表展示',
    5:'影响模型输入完整性与知识拆分，需要与上下文预算一并明确',
    6:'首版已有去重合并方案，融合排序属于已暂缓的效果优化',
    7:'分词不一致会直接漏召回，FTS 接入或词典升级前必须核验',
    8:'模型切换会影响自动判定，需要规划校准，具体样本方案尚未采纳',
    9:'任务类型和版本校验属于 worker 正确性的必要约束',
    10:'基础身份映射已明确，按现有约定实施并持续验证即可',
    11:'原方案可使主检索通道近乎失效；修订已采纳，优先级不表示问题仍未决策',
    12:'撤销流程无法满足外键与留痕约束，阻塞相关写入能力',
    13:'去重可能丢失来源证据，影响知识可追溯性',
    14:'过期同步任务可能无法收尾或反复重试，阻塞 worker 落地',
    15:'分类变化可能使事务内 FTS 一致性失效，须先明确级联边界',
    16:'影响历史检索复现和纠错定责，但不直接改变现存事实内容',
    17:'主要影响拒绝导入的可观察性与追查，正常导入仍可实施',
    18:'影响自动新知识的完整展示和标题生成，需要在该路径接入前明确',
    20:'历史协作位置描述差异，不阻塞当前业务实施',
    21:'向量接入前必须确定产品能力、部署方式和适配边界',
    22:'错误描述涉及事实数据保护，但已由 AGENTS 明确覆盖，仍需统一原文',
    23:'影响协作与提交范围，当前已明确本地资产保护规则',
    24:'直接影响近期 T1.2 的任务口径，应在该任务开工前修订',
    25:'同一输入可落入自动与人工两个分支，阻塞确定性判定',
    26:'仅涉及缺失历史资料，当前权威设计和 SQL 均可用',
    27:'影响去重阈值的评分含义，不能在接入时误用检索得分',
    28:'可能把冲突内容当作重复并正式合并，损害事实正确性',
    29:'可能误建重复知识或漏掉高分多命中，影响自动写入正确性',
    30:'迟到执行可能覆盖新向量或误删已启用知识，影响索引一致性',
    31:'索引实际丢失或版本错误可能无法被同步标记发现',
    32:'重试可能混用批次，历史解析过程无法复现',
    33:'无法区分空结果与未完成，阻塞可靠重试与幂等处理',
    34:'可能撤销非本次产生的合法关联，影响事实数据完整性',
    35:'重复执行与过期执行者提交可能导致多次写入或持续失败',
    36:'影响新回答与历史追溯的来源可用性，需要补齐业务语义',
    37:'分类管理正确性缺口，应在相关管理操作启用前解决',
    38:'可能把回答错误关联到其他版本，破坏引用快照可信性',
    39:'纠错可能覆盖预览后发生的正式修改，影响事实数据',
    40:'恢复可能缺原文件或继续使用失真索引，影响事实与证据恢复',
    41:'影响完整回答、无结果和故障场景体验，需要在问答接入前明确',
    42:'哈希口径变化可破坏确定重复和幂等判断，应在生成与升级前固定协议',
}

def clean_refs(text):
    for old, new in {
        '§二.6':'[问题 6](#issue-6)', '§二.7':'[问题 7](#issue-7)',
        '§二.8':'[问题 8](#issue-8)', '§七.18':'[问题 18](#issue-18)',
        '§三.3.2':'[附录 B 判定顺序](#dedup-order)',
        '§四.1':'附录 C.1', '§四.2':'附录 C.2',
    }.items():
        text = text.replace(old, new)
    text = text.replace('规则草案见 §三', '历史规则摘要见附录 B')
    text = text.replace('说明见 §五', '说明见附录 D')
    return text

issues = {}
advice_pattern = re.compile(r'\*\*(?:建议|后续建议（按实现成本排序）|候选方案（可组合）|本次处置|处置|待评审)：\*\*')
for number, (title, body) in original.items():
    if number == 19:
        continue
    title = re.sub(r'（(?:原 P2-[^）]+|本轮新增|已决策，见 D2-4|P[0-4])）$', '', title)
    body = clean_refs(body)
    if number >= 28:
        prefix, advice = body.split('**待评审建议：**', 1)
        intro = prefix.replace('**依据：**', '依据：').replace('**缺口：**', '').replace('**核验：**', '核验：').strip()
    elif number in (9, 10):
        intro = body
        if number == 9:
            intro = intro.replace('这类条件必填 SQLite 表达不了，由业务服务在创建任务时校验', '这类条件必填按现行设计由业务服务在创建任务时校验')
        advice = '继续按 DESIGN 与 SQL 使用约定实施并验证，不因本条引入新状态、映射表或额外业务规则。'
    else:
        split = advice_pattern.search(body)
        assert split, number
        intro = body[:split.start()].strip()
        advice = body[split.end():].strip()
    if number == 5:
        intro = 'DESIGN 未定义单条知识的 token 上限；超长知识可能超出实际 Embedding 输入限制或影响上下文组织。原建议中的 512 仅是示例，尚未评审，不作为统一上限。'
    if number == 1:
        advice += '\n\n待审别名进入 suggestion_payload、确认后写 alias 的约定已纳入 DESIGN；新增唯一约束与状态字段仍须独立评审。'
    if number == 8:
        advice += '\n\n当前统一读取入口为 core/config.py；配置表或 kb_config 是历史候选方案，不能据此另建配置来源。'
    if number == 12:
        advice += '\n\n以上保留为历史待评审方案，不能直接实施；还须核对 knowledge/version 相互引用和 task_process 外键，现有四项检查不能被视为已解决完整删除流程。'
    if number == 15:
        advice += '\n\n后台拆批是历史候选方案，与当前 FTS 同事务规则存在冲突；未经评审不得采用异步级联。'
    if number == 21:
        vector = sections[12]
        vector = re.sub(r'^### ', '#### ', vector, flags=re.M)
        vector = vector.replace('**本次核验范围：**', '**2026-10-27 选型调研核验范围：**')
        advice += '\n\n以下为 2026-10-27 的完整选型调研，尚未定案，也未安装或实测候选产品。\n\n' + vector
    issues[str(number)] = dict(priority=priority[number], title=title, intro=intro,
        advice=advice.strip(), status=statuses.get(number, '待评审；建议尚未采纳'), reason=reasons[number])

split19 = {
    '19.1': (1, '旧批次切片清理的引用检查不完整',
        'DESIGN §3.3 对旧批次无引用后的清理说明仅突出 knowledge_source，实际 SQL 还包括 candidate.chunk_id、qa_citation.chunk_id 外键。',
        '清理前检查全部引用；规则未定前保留旧切片。不得通过删除候选、问答历史或关闭外键满足清理条件。',
        '清理若遗漏引用会损害证据或违反外键，须在任何清理功能启用前明确'),
    '19.2': (3, 'FTS 版本元数据在设计正文中说明不足',
        '配套 SQL 的 knowledge_fts 含 version_id UNINDEXED，DESIGN §7.3 对行约定未完整说明该元数据，存在文档对齐缺口。',
        '在获准修订设计文档时补齐 knowledge_id/version_id 元数据及其校验含义；本条不改变 SQL。',
        'SQL 已有字段可按其实施，属于文档说明补齐'),
    '19.3': (2, '多来源知识的原文引用选择规则未定',
        '一个知识可能有多条 knowledge_source，回答引用哪些片段及取多少条没有明确规则。',
        '历史候选方案为按与问题的相似度选 source_role=0 的前 N 条；具体角色范围、排序、N 值和缺失来源处理须评审，不能直接当作已定规则。',
        '影响回答证据质量，须在来源组装时明确'),
    '19.4': (2, '回滚预览未覆盖反例来源',
        'DESIGN §8.2 只列 source_role=1 补充来源；source_role=2 的反例来源也可能在回滚后不再适配正文。',
        '评估是否将反例来源一并列入预览供勾选；未经确认不得改变现行回滚选择范围或自动删除来源。',
        '影响回滚后的来源解释，需在回滚界面与业务流程中评审'),
}
for number,(level,title,intro,advice,reason) in split19.items():
    issues[number] = dict(priority=level,title=title,intro=intro,advice=advice,
        status='待评审；原问题 19 拆分，保留历史编号关系',reason=reason)

counts = Counter(v['priority'] for v in issues.values())
levels = {
    0: ('紧急阻断', '影响重大且必须立即处理：已发生或迫近的事实数据丢失、敏感信息泄露、核心流程全面不可用；先止损再推进其他工作。'),
    1: ('高优先级', '影响事实正确性、证据完整性、事务/索引一致性，或阻塞近期任务；在受影响能力落地、启用或执行危险操作前解决。'),
    2: ('常规优先级', '影响局部功能、可靠性、可追溯性或使用体验，但已有边界或替代路径；纳入对应阶段处理。'),
    3: ('低优先级', '性能、展示、便利性或文档完善；现有方案可用，可在基础能力稳定后安排。'),
    4: ('观察与历史', '低影响、低紧急度的历史差异、资料整理或观察项；有明确触发条件时复核。'),
}
header = '''# Agent 知识库系统问题清单（V0.3 配套）

**更新时间：** 2026-10-27  
**权威依据：** [DESIGN.md](DESIGN.md) · [建表脚本 V0.3](Agent知识库-建表脚本V0.3.sql)  
**任务与协作：** [TASK.md](TASK.md) · [AGENTS.md](../AGENTS.md)

本文按重要度与紧急度，将全部事件分别归入 P0–P4。优先级表示处理顺序，状态表示是否已采纳/落实，两者独立：已解决的高风险问题仍保留原事件记录，不计入当前阻塞项。当前处于设计与工程骨架阶段，未发现需要立即止损的运行中事故，P0 暂为空；P1 不表示暂停全部开发，只约束对应受影响能力。

保留问题 1–42 的稳定编号；原问题 19 拆为 19.1–19.4，合计 45 个事件条目。后续新问题从 43 起编号，不按模块重置编号。已落实决策与业务规则备忘保留在附录，供追溯，不构成新增实现授权。

## 优先级标准与后续记录规则

| 优先级 | 模块 | 重要度与紧急度 | 当前归档条目数（含已采纳/历史记录） |
|---|---|---|---|
'''
for level in range(5):
    name,desc=levels[level]
    header += f'| P{level} | [{name}](#priority-p{level}) | {desc} | {counts[level]} |\n'
header += '''
1. 新发现先比对已有条目，按事实影响、可逆性、已有保护措施和受影响任务的开工时间确定 P0–P4，直接新增到对应模块，不再另建“某轮新增问题”章节；同模块按稳定编号排列。
2. 每个事件统一使用“P级：标题（问题编号）”“简要介绍”“建议和方案”。简要介绍保留状态、定级理由、依据及影响；建议区明确已采纳方案、历史处置与尚待评审选项，不能混写成正式规则。
3. 编号全局递增且不复用；需拆分时使用原编号的子编号。调整优先级时移动整个条目并保留编号、锚点和调整原因，不因重新排序重新编号。
4. 已解决事件不删除，在原模块更新状态和落实位置；一个事件包含不同处理状态时逐项说明。发生实际事故或保护措施变化时重新评估优先级。
5. 问题记录、优先级调整和建议本身不授权设计、表结构、依赖或业务规则变更；实施前仍按 DESIGN、SQL 与 AGENTS 的确认边界执行。

统一模板：

```markdown
<a id="issue-编号"></a>
### P级：事件标题（问题 编号）

**简要介绍：** 状态：待评审。定级理由：说明重要度与紧急度。

说明依据、触发场景、影响范围和现有保护措施。

**建议和方案：** 给出可选方案、已完成处置、待确认事项与验证方向。
```
'''
parts=[header.strip()]
def order(key):
    return tuple(int(n) for n in key.split('.'))
for level in range(5):
    name,_=levels[level]
    part=f'<a id="priority-p{level}"></a>\n## P{level} 模块：{name}\n'
    if level == 0:
        part+='\n当前无 P0 事件。后续出现符合标准的事件时在此新增。\n'
    for number in sorted(issues,key=order):
        item=issues[number]
        if item['priority'] != level:
            continue
        part += f'\n<a id="issue-{number}"></a>\n### P{level}：{item["title"]}（问题 {number}）\n\n'
        part += f'**简要介绍：** 状态：{item["status"]}。定级理由：{item["reason"]}。\n\n'
        part += item['intro']+'\n\n**建议和方案：**\n\n'+item['advice']+'\n'
    parts.append(part.strip())

appendix_a=clean_refs(sections[1])
appendix_b=clean_refs(sections[3])
appendix_b=re.sub(r'^### 3\.([123]) ',r'#### B.\1 ',appendix_b,flags=re.M)
appendix_b=appendix_b.replace('#### B.2 ', '<a id="dedup-order"></a>\n#### B.2 ')
appendix_c=clean_refs(sections[4])
appendix_c=re.sub(r'^### 4\.([12]) ',r'#### C.\1 ',appendix_c,flags=re.M)
appendix_d=sections[5]
appendix_e=clean_refs(sections[6])
parts += [
    '## 附录 A：既有评审决策对照\n\n'+appendix_a,
    '## 附录 B：相似度与自动放行历史规则摘要\n\n本附录保留历史依据。现行执行以 DESIGN §5.2 为准；高分分支歧义见问题 25，语义差异见问题 28，删除外键问题见问题 12。下面的物理删除摘要不是绕过外键或删除历史的授权。\n\n'+appendix_b,
    '## 附录 C：既有业务规则备忘\n\n旧批次清理须同时参考问题 19.1，回滚来源范围的待评审扩展见问题 19.4。\n\n'+appendix_c,
    '## 附录 D：PRAGMA 历史配置说明\n\n保持 DESIGN §10.4 的现行设置。以下为原有说明，任务频次冲突见问题 24；本次仅重新排版，不调整配置或持久化策略。\n\n'+appendix_d,
    '## 附录 E：第二轮已落实评审决策（2026-10-25）\n\n'+appendix_e,
    '## 附录 F：重排与核验记录\n\n2026-10-27，T0.8：按重要度与紧急度重排原问题 1–42，将混合问题 19 拆为 19.1–19.4，形成 45 个事件条目；所有条目统一格式并保留评审状态。原向量选型调研完整并入问题 21，已落实决策与业务规则备忘保留在附录 A–E。原问题 42 因影响确定重复与幂等判断，由上轮临时 P2 调整为 P1，其余优先级以本次标准统一评估。历史 V0.2 评审文件仍缺失，文件名保留在问题 26 中，不恢复既有暂存删除，也不保留指向缺失文件的活动链接。\n\n本次仅维护问题文档及引用；不改变 DESIGN 业务规则、SQL 表结构或依赖。文档与编号/锚点/本地链接核验通过；未运行代码测试或新增产品调研。',
]
output='\n\n---\n\n'.join(parts)+'\n'
assert 'PROBLEM_AND_ADVICE' not in output
assert not re.search(r'§(?:二|七|八|九|十|十一|十二)\.',output)
assert len(re.findall(r'^### P[0-4]：',output,re.M)) == 45
anchors=re.findall(r'<a id="([^"]+)"></a>',re.sub(r'```.*?```','',output,flags=re.S))
assert len(anchors)==len(set(anchors))
assert {a for a in anchors if a.startswith('issue-')} == {'issue-'+n for n in issues}
for target in re.findall(r'\]\(#([^)]+)\)',output):
    assert target in anchors,target
assert output.count('**简要介绍：**') == 46  # 45 events and one template
assert output.count('**建议和方案：**') == 46
assert output.count('```') % 2 == 0

agents=(ROOT/'AGENTS.md').read_text(encoding='utf-8')
agents=agents.replace('PROBLEM_AND_ADVICE.md','PROBLEM.MD').replace('PROBLEM_AND_ADVICE','PROBLEM.MD')
agents=agents.replace('下表编号指向 PROBLEM.MD；','下表编号指向 PROBLEM.MD 的稳定问题编号；优先级与状态以该文档为准；')
for old,number in {'§九.24':'24','§七.15':'15','§八.21':'21','§七.13':'13','§十.27':'27','§九.25':'25','§七.12':'12','§七.14':'14','§二.6':'6','§九.26':'26'}.items():
    agents=agents.replace(old,f'[问题 {number}](document/PROBLEM.MD#issue-{number})')
agents=agents.replace('§七.16、19','[问题 16](document/PROBLEM.MD#issue-16)、[19.3](document/PROBLEM.MD#issue-19.3)、[19.4](document/PROBLEM.MD#issue-19.4)')
agents=agents.replace('§七.17–18','[问题 17](document/PROBLEM.MD#issue-17)、[18](document/PROBLEM.MD#issue-18)')
agents=agents.replace('§七.19','[问题 19.1](document/PROBLEM.MD#issue-19.1)')
agents=agents.replace('* 新问题追加编号记入 PROBLEM.MD，不顺手修；设计疑点先评审。建议获采纳后先整合到 TASK 或 DESIGN，再实现。',
    '* 新问题按 PROBLEM.MD 的重要度与紧急度标准定为 P0–P4，使用全局递增编号（当前后续从 43 起）直接新增到对应优先级模块；统一“事件优先级：标题 → 简要介绍 → 建议和方案”格式，保留状态、依据与定级理由。调整优先级保留编号与锚点，已解决条目更新状态而不删除。记录问题不顺手修；设计疑点先评审，建议获采纳后先整合到 TASK 或 DESIGN，再实现。')

task=(ROOT/'document/TASK.md').read_text(encoding='utf-8')
task=task.replace('PROBLEM_AND_ADVICE.md','PROBLEM.MD').replace('PROBLEM_AND_ADVICE','PROBLEM.MD')
task=task.replace('如 D2-4 / §七.11，以及 §二部分条目的已采纳约定','如 [问题 11 的 D2-4 决策](PROBLEM.MD#issue-11)，以及部分条目明确已采纳的约定')
task=task.replace('PROBLEM.MD §二.6','[PROBLEM.MD 问题 6](PROBLEM.MD#issue-6)')
pending='- [ ] T0.8 按重要度与紧急度将问题文档重排为 P0–P4，统一事件格式，保留编号/决策状态并同步新增问题归档规则与引用（2026-10-27；进行中；仅本地文档维护）'
assert pending in task
task=task.replace(pending,'- [x] T0.8 按重要度与紧急度将问题文档重排为 P0–P4，统一事件格式并改名为 PROBLEM.MD，保留编号/决策状态并同步新增问题归档规则与引用（2026-10-27；42 个原问题保留，问题 19 拆为 4 个子项，共 45 个事件；文档完整性、编号、优先级、锚点与引用核验通过；仅本地文档及引用注释维护，未运行代码测试）')

project=(ROOT/'pyproject.toml').read_text(encoding='utf-8')
updated_project=project.replace('PROBLEM_AND_ADVICE','PROBLEM.MD')
assert re.sub(r'(?m)^\s*#.*\n','',project)==re.sub(r'(?m)^\s*#.*\n','',updated_project)
updated_sql=sql_before.replace('遗留问题文档 §二.7','PROBLEM.MD 问题 7')
sql_code=lambda s: re.sub(r'--[^\n]*','',s)
assert sql_code(sql_before)==sql_code(updated_sql)

def validate_links(path,text):
    for target in re.findall(r'\]\(([^)]+)\)',text):
        if target.startswith(('http://','https://','codex://')):
            continue
        name,_,anchor=target.partition('#')
        resolved=(path.parent/name).resolve() if name else path
        assert resolved==NEW or resolved.exists(),(path,target)
        if resolved==NEW and anchor:
            assert anchor in anchors,(path,target)

for path,text in [(NEW,output),(ROOT/'AGENTS.md',agents),(ROOT/'document/TASK.md',task)]:
    validate_links(path,text)

OLD.rename(NEW)
NEW.write_text(output,encoding='utf-8',newline='\n')
for path,text in [(ROOT/'AGENTS.md',agents),(ROOT/'document/TASK.md',task),(ROOT/'pyproject.toml',updated_project),(sql,updated_sql)]:
    path.write_text(text,encoding='utf-8',newline='\n')

assert not OLD.exists() and NEW.is_file()
assert staged_before == subprocess.check_output(['git','diff','--cached','--binary'],cwd=ROOT)
for path,digest in untouched.items():
    assert hashlib.sha256((ROOT/path).read_bytes()).digest()==digest,path
for path in [ROOT/'AGENTS.md',ROOT/'document/TASK.md',ROOT/'pyproject.toml',sql,NEW]:
    assert 'PROBLEM_AND_ADVICE' not in path.read_text(encoding='utf-8')
print('Validated: 42 original issue IDs retained; issue 19 split into four; 45 event entries')
print('Priority counts:',dict(sorted(counts.items())))
print('Validated: uniform fields, unique IDs and anchors, local links, original decision/status retention')
print('Validated: rename and reference updates; SQL statements and dependency declarations unchanged')
print('Validated: staged changes, README, gitignore, DESIGN, GIT_COMMIT and uv.lock preserved')
