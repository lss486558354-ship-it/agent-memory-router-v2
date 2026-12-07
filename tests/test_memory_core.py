"""memory_core 的行为测试。

这些用例守的是**系统的核心承诺**：
1. 索引只返回摘要，原文必须按 ID 单独取
2. 记录 ID 不能变成文件系统路径（目录穿越）
3. 检索通配符必须被转义（否则 `50%` 会搜出整个库）
4. 越界参数被夹住，而不是悄悄放大
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import memory_core as core  # noqa: E402


@pytest.fixture()
def memory_home(tmp_path: Path) -> Path:
    """把项目根目录指到临时目录。

    `configure()` 会同时重置 DB 路径与 `_schema_ready`，
    比逐个 monkeypatch 模块常量更接近真实使用方式。
    """
    core.configure(tmp_path)
    core.init_db()
    return tmp_path


def add(**overrides: object) -> dict:
    payload = {
        "type": "decision",
        "title": "默认摘要",
        "content": "默认正文",
        "keywords": "alpha,beta",
    }
    payload.update(overrides)
    return core.add_entity(**payload)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 写入与读取
# ---------------------------------------------------------------------------


def test_add_writes_index_and_raw_file(memory_home: Path) -> None:
    record = add(title="选用 SQLite", content="完整背景在这里")

    assert record["id"] == "D_0001"
    assert record["type"] == "decision"
    assert record["update_version"] == 1

    raw_file = memory_home / "raw_data" / "D_0001" / "raw.txt"
    assert raw_file.exists()
    assert raw_file.read_text(encoding="utf-8") == "完整背景在这里"


def test_ids_increment_per_type(memory_home: Path) -> None:
    assert add(type="decision")["id"] == "D_0001"
    assert add(type="decision")["id"] == "D_0002"
    # 不同类型各自计数，互不干扰
    assert add(type="code_change")["id"] == "C_0001"
    assert add(type="issue")["id"] == "I_0001"
    # 未知类型走 DEFAULT_PREFIX
    assert add(type="weird-type")["id"] == "M_0001"


def test_unicode_round_trip(memory_home: Path) -> None:
    text = "中文、emoji ✅、以及 Windows 路径 D:\\gywlw\\x"
    record = add(content=text)

    fetched = core.read_raw_data(record["id"])
    assert fetched["content"] == text


def test_empty_title_is_rejected(memory_home: Path) -> None:
    with pytest.raises(core.MemoryRouterError):
        add(title="   ")


def test_duplicate_explicit_id_is_rejected(memory_home: Path) -> None:
    add(record_id="D_0001")
    with pytest.raises(core.DuplicateRecord):
        add(record_id="D_0001")


# ---------------------------------------------------------------------------
# 检索：只返回摘要
# ---------------------------------------------------------------------------


def test_search_does_not_return_raw_content(memory_home: Path) -> None:
    """这是系统的核心承诺：检索结果里不能夹带正文。"""
    add(title="关于缓存的决定", content="这是一段很长的正文" * 100)

    results = core.search_memory("缓存")

    assert len(results) == 1
    assert "content" not in results[0]
    assert "file_path" in results[0]


def test_search_matches_title_keywords_and_id(memory_home: Path) -> None:
    add(title="缓存策略", keywords="redis,ttl")
    add(title="完全不相关的内容", keywords="other")

    assert len(core.search_memory("缓存")) == 1
    assert len(core.search_memory("redis")) == 1
    assert len(core.search_memory("D_0001")) == 1
    assert len(core.search_memory("找不到的词")) == 0


def test_search_filters_by_type(memory_home: Path) -> None:
    add(type="decision", title="共同关键词")
    add(type="issue", title="共同关键词")

    assert len(core.search_memory("共同")) == 2
    assert len(core.search_memory("共同", type="decision")) == 1


def test_like_wildcards_are_escaped(memory_home: Path) -> None:
    """不转义的话，搜 `%` 会返回整个库 —— 搜索结果看起来"很全"，其实全错。"""
    add(title="折扣 50%")
    add(title="完全无关")

    results = core.search_memory("50%")

    assert len(results) == 1
    assert results[0]["title"] == "折扣 50%"


def test_underscore_is_escaped(memory_home: Path) -> None:
    add(title="a_b")
    add(title="axb")

    results = core.search_memory("a_b")

    assert len(results) == 1
    assert results[0]["title"] == "a_b"


def test_search_limit_is_clamped(memory_home: Path) -> None:
    for i in range(5):
        add(title=f"记录 {i}")

    assert len(core.search_memory("", limit=2)) == 2
    # 超过上限也不会真的返回一万条
    assert len(core.search_memory("", limit=10_000)) == 5


def test_empty_keyword_returns_recent(memory_home: Path) -> None:
    add(title="第一条")
    add(title="第二条")

    results = core.search_memory("")

    assert {r["title"] for r in results} == {"第一条", "第二条"}


# ---------------------------------------------------------------------------
# 安全：目录穿越
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_id",
    [
        "../../etc/passwd",
        "D_0001/../../secret",
        "..\\..\\windows\\win.ini",
        "D_0001/raw.txt",
        "a b",
        "1leading_digit",
        "",
        "A" * 101,
    ],
)
def test_path_traversal_ids_are_rejected(memory_home: Path, bad_id: str) -> None:
    add()  # 确保库里有记录，排除「因为库空才失败」

    with pytest.raises(core.MemoryRouterError):
        core.read_raw_data(bad_id)


def test_valid_id_still_works(memory_home: Path) -> None:
    record = add()

    assert core.read_raw_data(record["id"])["id"] == record["id"]


# ---------------------------------------------------------------------------
# 大小上限
# ---------------------------------------------------------------------------


def test_oversized_raw_is_refused(
    memory_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """超过上限就拒绝整篇加载 —— 否则等于把上下文炸弹放进来了。"""
    record = add(content="x" * 500)
    monkeypatch.setattr(core, "MAX_RAW_BYTES", 100)

    with pytest.raises(core.MemoryRouterError):
        core.read_raw_data(record["id"])


def test_max_chars_truncates(memory_home: Path) -> None:
    record = add(content="0123456789")

    result = core.read_raw_data(record["id"], max_chars=4)

    assert result["content"] == "0123"
    assert result["truncated"] is True


# ---------------------------------------------------------------------------
# 更新与关系
# ---------------------------------------------------------------------------


def test_update_increments_version_and_rewrites_raw(memory_home: Path) -> None:
    record = add(content="旧内容")

    updated = core.update_entity(
        record["id"], title="新摘要", content="新内容"
    )

    assert updated["update_version"] == 2
    assert updated["title"] == "新摘要"
    assert core.read_raw_data(record["id"])["content"] == "新内容"


def test_update_without_content_keeps_raw(memory_home: Path) -> None:
    record = add(content="原始内容")

    core.update_entity(record["id"], title="只改标题")

    assert core.read_raw_data(record["id"])["content"] == "原始内容"


def test_relations_round_trip(memory_home: Path) -> None:
    first = add(title="旧方案")
    second = add(title="新方案")

    core.add_relation(second["id"], first["id"], "supersedes")

    outgoing = core.relations_for(second["id"])["outgoing"]
    incoming = core.relations_for(first["id"])["incoming"]
    assert outgoing == [
        {"target_id": first["id"], "relation_type": "supersedes"}
    ]
    assert incoming == [
        {"source_id": second["id"], "relation_type": "supersedes"}
    ]


def test_relation_to_missing_record_is_rejected(memory_home: Path) -> None:
    record = add()

    with pytest.raises(core.RecordNotFound):
        core.add_relation(record["id"], "D_9999", "related_to")


def test_self_relation_is_rejected(memory_home: Path) -> None:
    record = add()

    with pytest.raises(core.MemoryRouterError):
        core.add_relation(record["id"], record["id"], "related_to")


# ---------------------------------------------------------------------------
# 统计
# ---------------------------------------------------------------------------


def test_stats_counts(memory_home: Path) -> None:
    first = add(type="decision")
    second = add(type="issue")
    core.add_relation(second["id"], first["id"], "caused_by")

    info = core.stats()

    assert info["entities"] == 2
    assert info["relations"] == 1
    assert info["by_type"] == {"decision": 1, "issue": 1}


# ---------------------------------------------------------------------------
# 项目自治
# ---------------------------------------------------------------------------


def test_configure_sets_project_paths(tmp_path: Path) -> None:
    root = core.configure(tmp_path)

    assert root == tmp_path.resolve()
    assert core.DB_PATH == tmp_path.resolve() / "memory.db"
    assert core.RAW_DIR == tmp_path.resolve() / "raw_data"


def test_projects_are_isolated(tmp_path: Path) -> None:
    project_a = tmp_path / "a"
    project_b = tmp_path / "b"
    project_a.mkdir()
    project_b.mkdir()

    core.configure(project_a)
    core.init_db()
    core.add_entity(type="note", title="A 的记录", content="A 的正文")

    core.configure(project_b)
    core.init_db()

    assert core.search_memory("A 的记录") == []

    core.configure(project_a)
    assert len(core.search_memory("A 的记录")) == 1


def test_legacy_db_is_migrated(tmp_path: Path) -> None:
    core.configure(tmp_path)
    core.init_db()
    record = core.add_entity(type="note", title="旧记录", content="旧正文")

    legacy_dir = tmp_path / "data"
    legacy_dir.mkdir()
    legacy_db = legacy_dir / "memory.db"

    # 连同 WAL/SHM 一起搬，确保未 checkpoint 的事务不丢
    for suffix in ("", "-wal", "-shm"):
        source = Path(str(core.DB_PATH) + suffix)
        if source.exists():
            shutil.copy2(source, Path(str(legacy_db) + suffix))
            source.unlink()

    core.configure(tmp_path)
    info = core.init_db()

    assert info["migrated_from"] == str(legacy_db)
    assert core.read_raw_data(record["id"])["content"] == "旧正文"
    assert legacy_db.exists()  # 旧库保留，可回退


# ---------------------------------------------------------------------------
# 迁移：原文路径相对化与回退
# ---------------------------------------------------------------------------


def set_file_path(record_id: str, path: str) -> None:
    """模拟旧版本写入的绝对路径，或人为篡改索引。"""
    with core.connect() as conn:
        conn.execute(
            "UPDATE entities SET file_path = ? WHERE id = ?",
            (path, record_id),
        )


def test_new_record_stores_relative_posix_path(memory_home: Path) -> None:
    """新写入必须是相对路径，且用 / 分隔，跨平台和迁移都不依赖旧根。"""
    record = add()

    assert record["file_path"] == "raw_data/D_0001/raw.txt"
    assert "\\" not in record["file_path"]


def test_read_after_project_move(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """整个项目目录移动后，旧记录仍可读。"""
    original = tmp_path / "original"
    original.mkdir()
    core.configure(original)
    core.init_db()
    record = core.add_entity(
        type="note", title="迁移测试", content="迁移后仍可读"
    )

    moved = tmp_path_factory.mktemp("moved") / "project"
    shutil.move(str(original), str(moved))
    core.configure(moved)

    assert core.read_raw_data(record["id"])["content"] == "迁移后仍可读"


def test_legacy_absolute_path_falls_back_to_id(
    memory_home: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """旧机绝对路径不在当前 RAW_DIR 下时，按记录 ID 回退。"""
    record = add(content="旧正文")
    old_home = tmp_path_factory.mktemp("old_home")
    legacy = old_home / "raw_data" / record["id"] / "raw.txt"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("旧正文", encoding="utf-8")
    set_file_path(record["id"], str(legacy))

    assert core.read_raw_data(record["id"])["content"] == "旧正文"


def test_absolute_path_outside_raw_dir_is_not_read(memory_home: Path) -> None:
    """RAW_DIR 之外的绝对路径不能被信任，即使文件存在。"""
    record = add(content="合法正文")
    secret = memory_home / "secret.txt"
    secret.write_text("不应读到", encoding="utf-8")
    shutil.rmtree(memory_home / "raw_data" / record["id"])
    set_file_path(record["id"], str(secret))

    with pytest.raises(core.RecordNotFound):
        core.read_raw_data(record["id"])


def test_relative_path_outside_raw_dir_is_rejected(memory_home: Path) -> None:
    """相对路径也不能用 ../ 跳出 RAW_DIR。"""
    record = add()
    secret = memory_home.parent / "secret.txt"
    secret.write_text("不应读到", encoding="utf-8")
    shutil.rmtree(memory_home / "raw_data" / record["id"])
    set_file_path(record["id"], "../secret.txt")

    with pytest.raises(core.RecordNotFound):
        core.read_raw_data(record["id"])


def test_missing_raw_reports_attempted_paths(memory_home: Path) -> None:
    """两条路径都不存在时，错误信息要列出尝试过的路径。"""
    record = add()
    shutil.rmtree(memory_home / "raw_data" / record["id"])

    with pytest.raises(core.RecordNotFound) as excinfo:
        core.read_raw_data(record["id"])

    message = str(excinfo.value)
    assert "已尝试" in message
    assert "raw_data" in message
    assert record["id"] in message


def test_update_refreshes_file_path_to_relative(memory_home: Path) -> None:
    """更新正文时顺手把旧绝对路径改成相对路径。"""
    record = add(content="旧内容")
    set_file_path(
        record["id"],
        str(memory_home / "raw_data" / record["id"] / "raw.txt"),
    )

    updated = core.update_entity(record["id"], content="新内容")

    assert updated["file_path"] == "raw_data/D_0001/raw.txt"
    assert core.read_raw_data(record["id"])["content"] == "新内容"


# ---------------------------------------------------------------------------
# 项目根自动发现
# ---------------------------------------------------------------------------


def test_find_project_root_prefers_memory_db(tmp_path: Path) -> None:
    project = tmp_path / "project"
    sub = project / "sub"
    sub.mkdir(parents=True)
    (project / "memory.db").touch()
    (sub / ".git").mkdir()

    found = core.find_project_root(sub, stop_at=tmp_path)

    assert found == (project.resolve(), "memory.db")


def test_find_project_root_falls_back_to_mcp_json(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / ".mcp.json").write_text("{}", encoding="utf-8")
    (project / ".git").mkdir()

    found = core.find_project_root(project, stop_at=tmp_path)

    assert found == (project.resolve(), ".mcp.json")


def test_find_project_root_uses_git_last(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / ".git").mkdir()

    found = core.find_project_root(project, stop_at=tmp_path)

    assert found == (project.resolve(), ".git")


def test_find_project_root_returns_none_within_boundary(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()

    assert core.find_project_root(empty, stop_at=tmp_path) is None
