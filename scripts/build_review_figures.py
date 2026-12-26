"""Build editable Mermaid sources and PNG previews from the frozen V3 schema."""
from pathlib import Path
import sqlite3

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "documentation" / "diagrams"
FONT_CANDIDATES = [
    Path("C:/Windows/Fonts/msyh.ttc"),
    Path("C:/Windows/Fonts/simsun.ttc"),
    Path("C:/Windows/Fonts/arial.ttf"),
]


def font(size):
    for path in FONT_CANDIDATES:
        if path.is_file():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


def load_schema():
    conn = sqlite3.connect(":memory:")
    sql = (ROOT / "schema_v3" / "0001.sql").read_text(encoding="utf-8")
    for statement in sql.split(";"):
        if statement.strip():
            conn.execute(statement)
    tables = {}
    for (name,) in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ):
        columns = conn.execute(f'PRAGMA table_info("{name}")').fetchall()
        foreign_keys = conn.execute(f'PRAGMA foreign_key_list("{name}")').fetchall()
        unique_sets = []
        for index in conn.execute(f'PRAGMA index_list("{name}")').fetchall():
            if index[2]:
                cols = tuple(row[2] for row in conn.execute(f'PRAGMA index_info("{index[1]}")'))
                unique_sets.append(cols)
        tables[name] = {"columns": columns, "foreign_keys": foreign_keys, "unique_sets": unique_sets}
    field_count = sum(len(item["columns"]) for item in tables.values())
    if len(tables) != 22 or field_count != 175:
        raise RuntimeError(f"Expected repair schema 22/175, found {len(tables)}/{field_count}")
    return tables, field_count


def mermaid_type(sql_type):
    value = (sql_type or "string").upper()
    if "INT" in value:
        return "int"
    if "REAL" in value or "FLOAT" in value or "DOUBLE" in value:
        return "float"
    if "BOOL" in value:
        return "boolean"
    if "DATE" in value or "TIME" in value:
        return "datetime"
    if "JSON" in value:
        return "json"
    if "BLOB" in value:
        return "blob"
    return "string"


def mermaid_sources(tables):
    lines = ["erDiagram"]
    composite_constraints = []
    for name, details in tables.items():
        entity = name.upper()
        lines.append(f"    {entity} {{")
        for col in details["columns"]:
            col_name, sql_type, not_null, default, primary_key = col[1], col[2], col[3], col[4], col[5]
            tags = []
            if primary_key:
                tags.append("PK")
            if any(fk[3] == col_name for fk in details["foreign_keys"]):
                tags.append("FK")
            if any(len(unique_set) == 1 and unique_set[0] == col_name for unique_set in details["unique_sets"]):
                tags.append("UK")
            if not not_null:
                tags.append("NULL")
            tail = (" "+" ".join(tags)) if tags else ""
            lines.append(f"        {mermaid_type(sql_type)} {col_name}{tail}")
        lines.append("    }")
        for unique_set in details["unique_sets"]:
            if len(unique_set) > 1:
                composite_constraints.append(f"{name}({', '.join(unique_set)})")

    edges = []
    for child, details in tables.items():
        for fk in details["foreign_keys"]:
            _, _, parent, child_column, parent_column, *_ = fk
            nullable = not next(col[3] for col in details["columns"] if col[1] == child_column)
            parent_cardinality = "o|" if nullable else "||"
            edges.append(
                f"    {parent.upper()} {parent_cardinality}--o{{ {child.upper()} : \"{child_column}\""
            )
    lines.extend(sorted(edges))
    lines.append("\n    %% Composite unique constraints")
    lines.extend(f"    %% {constraint}" for constraint in sorted(composite_constraints))
    lines.append("\n    %% Generated from schema_v3/0001.sql; this describes the repair copy, not runtime evidence.")
    return "\n".join(lines)+"\n"


def draw_card(draw, box, name, fields):
    x, y, w, h = box
    draw.rounded_rectangle((x, y, x+w, y+h), radius=16, fill="#ffffff", outline="#334155", width=3)
    draw.rounded_rectangle((x, y, x+w, y+58), radius=16, fill="#e7eef6", outline="#334155", width=3)
    draw.rectangle((x, y+42, x+w, y+60), fill="#e7eef6")
    draw.text((x+18, y+9), name, fill="#0f172a", font=font(32))
    ypos = y+72
    for line in fields:
        draw.text((x+18, ypos), line, fill="#1e293b", font=font(24))
        ypos += 34


def relationship_labels(tables, name):
    details = tables[name]
    lines = []
    for fk in details["foreign_keys"]:
        _, _, parent, child_col, parent_col, *_ = fk
        nullable = not next(col[3] for col in details["columns"] if col[1] == child_col)
        line = f"FK {child_col} → {parent}.{parent_col}"
        if nullable:
            line += " (nullable)"
        lines.append(line)
    if not lines:
        keys = [col[1] for col in details["columns"] if col[5] or col[1] in {"version", "root_hash", "claim_id"}]
        lines = ["Key fields: "+", ".join(keys[:4])]
    for unique_set in details["unique_sets"]:
        if len(unique_set) > 1:
            lines.append("Unique: "+", ".join(unique_set))
    return lines[:5]


def render_er(tables, names, title, target):
    width, margin, gap = 2200, 80, 70
    col_width = (width-2*margin-gap)//2
    row_height, row_gap = 305, 28
    rows = (len(names)+1)//2
    height = 190+rows*(row_height+row_gap)+110
    image = Image.new("RGB", (width, height), "#f8fafc")
    draw = ImageDraw.Draw(image)
    draw.text((margin, 28), title, fill="#0f172a", font=font(48))
    draw.text((margin, 92), "SQLAlchemy/SQLite current schema: 22 tables, 175 fields · relationship keys only", fill="#475569", font=font(28))
    for i, name in enumerate(names):
        col, row = i % 2, i // 2
        x = margin+col*(col_width+gap)
        y = 155+row*(row_height+row_gap)
        fields = relationship_labels(tables, name)
        draw_card(draw, (x,y,col_width,row_height), name, fields)
    draw.text((margin, height-72), "Other columns are listed in the 22-table schema index. This static figure is not a migration or runtime test.", fill="#475569", font=font(22))
    image.save(target, format="PNG", optimize=True)


def render_architecture(target):
    width, height = 2200, 1540
    image = Image.new("RGB", (width,height), "#f8fafc")
    draw = ImageDraw.Draw(image)
    draw.text((90,35), "DailyHelper · current repair-copy architecture", fill="#0f172a", font=font(48))
    draw.text((90,100), "V3 repair copy · 22 tables / 175 fields · source-backed view, not deployment evidence", fill="#475569", font=font(28))

    def arrow(start, end, label, label_xy, color="#475569"):
        draw.line((start,end), fill=color, width=6)
        from math import atan2, cos, sin
        angle=atan2(end[1]-start[1],end[0]-start[0])
        size=22
        left=(end[0]-size*cos(angle-0.5),end[1]-size*sin(angle-0.5))
        right=(end[0]-size*cos(angle+0.5),end[1]-size*sin(angle+0.5))
        draw.polygon((end,left,right),fill=color)
        draw.text(label_xy,label,fill="#334155",font=font(24))

    boxes=[
        ((80,330,580,650),"浏览器界面",["Jinja2 + JavaScript + ethers.js","页面交互、钱包签名请求","交易哈希用于同步凭证"]),
        ((760,330,1260,650),"Flask 应用 · 8 Blueprints",["登录、任务、申请、评价、通知","权限、CSRF、钱包和托管同步","同步由页面操作触发"]),
        ((1510,220,2080,620),"SQLite · SQLAlchemy",["22 张表 / 175 个字段","任务、用户、钱包与托管绑定","评价、通知、同步事件及审计"]),
        ((1510,875,2080,1200),"只读 RPC 核验",["查询链状态与交易回执","核对链、合约、事件和确认数","不代表后台事件监听服务"]),
        ((760,1110,1260,1410),"Solidity 合约",["TaskEscrow：托管与仲裁","ReputationSBT：凭证与资格"]),
        ((80,1110,580,1410),"用户钱包 / EIP-1193",["由用户授权签名与发送交易","真实钱包端到端尚未验收"]),
    ]
    arrow((580,460),(760,460),"HTTP / 表单 / JSON",(590,415))
    arrow((1260,425),(1510,350),"事务化业务数据",(1280,335))
    arrow((1260,570),(1510,980),"只读 RPC 请求",(1300,760))
    arrow((1510,1050),(1260,1255),"状态 / 回执读取",(1290,1090))
    arrow((330,650),(330,1110),"钱包提供者接口",(345,820))
    arrow((580,1260),(760,1260),"用户签名交易",(590,1215))

    colors={"浏览器界面":"#dbeafe","Flask 应用 · 8 Blueprints":"#dcfce7","SQLite · SQLAlchemy":"#fef3c7","只读 RPC 核验":"#ede9fe","Solidity 合约":"#fee2e2","用户钱包 / EIP-1193":"#e0f2fe"}
    for box,title,lines in boxes:
        x1,y1,x2,y2=box
        draw.rounded_rectangle(box,radius=24,fill=colors[title],outline="#334155",width=4)
        draw.text((x1+24,y1+22),title,fill="#0f172a",font=font(34))
        ypos=y1+86
        for line in lines:
            draw.text((x1+24,ypos),line,fill="#1e293b",font=font(25));ypos+=40
    draw.text((90,1490),"资金相关意图、哈希和状态由当前副本保存；无自动解锁、无真实部署或生产环境验证。",fill="#475569",font=font(24))
    image.save(target,format="PNG",optimize=True)


def render_escrow_state(target):
    """Render the current TaskEscrow status flow from source-backed rules."""
    width, height = 2500, 1500
    image = Image.new("RGB", (width, height), "#f8fafc")
    draw = ImageDraw.Draw(image)
    draw.text((100, 35), "TaskEscrow V3 · status transitions", fill="#0f172a", font=font(52))
    draw.text((100, 105), "Current repair-copy TaskEscrow.sol · source-backed diagram, not execution evidence", fill="#475569", font=font(28))

    def box(rect, title, lines, color):
        x1, y1, x2, y2 = rect
        draw.rounded_rectangle(rect, radius=26, fill=color, outline="#334155", width=4)
        draw.text((x1+28, y1+24), title, fill="#0f172a", font=font(36))
        y = y1+88
        for line in lines:
            draw.text((x1+28, y), line, fill="#1e293b", font=font(27))
            y += 43

    def arrow(points, label, label_xy, color="#475569"):
        draw.line(points, fill=color, width=6, joint="curve")
        from math import atan2, cos, sin
        x0, y0 = points[-2]
        x1, y1 = points[-1]
        angle = atan2(y1-y0, x1-x0)
        size = 24
        left = (x1-size*cos(angle-0.52), y1-size*sin(angle-0.52))
        right = (x1-size*cos(angle+0.52), y1-size*sin(angle+0.52))
        draw.polygon(((x1, y1), left, right), fill=color)
        draw.text(label_xy, label, fill="#334155", font=font(25))

    box((100, 190, 700, 420), "创建托管 → Locked", ["createEscrow：求助者发送 ETH", "冻结费率与 7 天释放期限"], "#dbeafe")
    box((100, 570, 700, 810), "Locked · 资金已锁定", ["求助者可确认完成或提出争议", "链上金额由合约托管"], "#fef3c7")
    box((970, 190, 1570, 420), "Completed · 已完成", ["releaseToHelper：求助者确认", "按创建时冻结费率支付帮助者"], "#dcfce7")
    box((970, 570, 1570, 810), "Disputed · 争议中", ["raiseDispute：进入仲裁投票", "达到票数阈值后按结果结算"], "#fee2e2")
    box((1820, 570, 2400, 810), "Resolved · 已裁决", ["投票阈值触发自动结算", "按胜出选项付款或退款"], "#ede9fe")
    box((970, 1050, 1650, 1320), "TimedOut · 超时退款", ["Locked 到期 7 天；Disputed 到期 14 天", "全额退回求助者，不扣手续费"], "#e0f2fe")

    arrow(((400, 420), (400, 570)), "", (0, 0))
    arrow(((700, 610), (970, 350)), "releaseToHelper() · 到期前", (705, 430))
    arrow(((700, 690), (970, 690)), "raiseDispute()", (745, 640))
    arrow(((700, 780), (850, 930), (970, 1050)), "claimTimeout() · ≥7 天", (700, 900))
    arrow(((1570, 690), (1820, 690)), "voteThreshold", (1590, 640))
    arrow(((1270, 810), (1270, 1050)), "claimTimeout() · ≥14 天", (1290, 900))
    draw.text((100, 1400), "Terminal transfers are guarded by the contract; this static figure does not validate deployment, recipient behavior, or chain recovery.", fill="#475569", font=font(22))
    image.save(target, format="PNG", optimize=True)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    tables, count = load_schema()
    (OUT/"current-er.mmd").write_text(mermaid_sources(tables),encoding="utf-8")
    core={"users","help_requests","help_offers","payments","reviews","wallet_links","wallet_challenges","escrow_bindings","escrow_sync_events","merkle_snapshots","admin_resolution_notes"}
    core_names=sorted(core)
    support_names=sorted(set(tables)-core)
    render_er(tables,core_names,"Current data model · core business and escrow",OUT/"current-er-core.png")
    render_er(tables,support_names,"Current data model · governance and supporting tables",OUT/"current-er-support.png")
    render_architecture(OUT/"current-architecture.png")
    (OUT/"taskescrow-state-current.mmd").write_text(
        """stateDiagram-v2\n    [*] --> Locked: createEscrow / requester sends ETH\n    Locked --> Completed: releaseToHelper / requester confirms before 7-day deadline\n    Locked --> Disputed: raiseDispute\n    Locked --> TimedOut: claimTimeout after 7 days / full refund to requester, no fee\n    Disputed --> Resolved: vote threshold / settle by winning option\n    Disputed --> TimedOut: claimTimeout after 14-day dispute deadline / full refund, no fee\n    note right of Locked: Fee rate and release deadline are frozen at creation\n    note right of Resolved: Pay helper or refund requester according to the vote\n""", encoding="utf-8")
    render_escrow_state(OUT/"taskescrow-state-current.png")
    (OUT/"current-architecture.mmd").write_text(
        """flowchart LR\n    B[Browser interface<br/>Jinja2 + JavaScript + ethers.js] -->|HTTP forms and JSON| F[Flask application<br/>8 Blueprints]\n    F -->|transactional business data| DB[(SQLite / SQLAlchemy<br/>22 tables / 175 fields)]\n    B -->|user-authorized signature and transaction| W[Browser wallet / EIP-1193]\n    W -->|signed user transaction| C[Solidity contracts<br/>TaskEscrow / ReputationSBT]\n    F -->|read-only state and receipt checks| RPC[Read-only RPC provider]\n    RPC -->|chain reads| C\n    F -->|synchronization requested by page action| DB\n""",encoding="utf-8")
    (OUT/"README.md").write_text(
        """# Current repair-copy figures\n\nThe editable Mermaid sources and PNG previews are generated from `schema_v3/0001.sql` and the current `TaskEscrow.sol` by `scripts/build_review_figures.py`. The schema source reports 22 tables and 175 fields. The core/support previews show primary and foreign-key relationships; the Mermaid ER source lists every column and relationship. The architecture and escrow-state figures describe the current source and are not evidence of deployment or end-to-end execution.\n\nRegenerate from this project copy with `python scripts/build_review_figures.py` (requires Pillow for PNG output).\n""",encoding="utf-8")
    print(f"Rendered current-schema figures for {len(tables)} tables and {count} fields into {OUT}")


if __name__=="__main__":
    main()
