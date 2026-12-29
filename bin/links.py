# -*- coding: utf-8 -*-
"""폴더를 훑을 때 '따라가면 안 되는 연결'만 가려냄 (LINKS_VER 1.0.0, 0.9.192 빌드 1)

12/24 중국 사용자 '案例 검색이 Everything 369개, 4Dir 81개': 재분석 표시(0x400)가 있으면 모두 건너뛰었는데, 원드라이브 같은
클라우드 폴더도 이 표시가 있음(꼬리표 0x9000?01A) → 원드라이브 안이 통째로 빠짐. 프로그램에 표시가 숨겨져 보이는 PC 에서는 안 생김.
진짜 연결(정션·심볼릭 링크)은 꼬리표에 '다른 곳을 가리킴' 비트(0x20000000)가 있음 → 그것만 안 따라감 (자기 위를 가리키면 끝없이 돎)."""
LINKS_VER = "1.0.0"
REPARSE = 0x400
SURROGATE = 0x20000000
ONLINE = 0x1000 | 0x40000 | 0x400000   # 온라인 전용 — 내용을 읽으면 내려받음


def is_link_st(st):
    """os.stat 결과(follow_symlinks=False)가 따라가면 안 되는 연결인가"""
    return bool(st.st_file_attributes & REPARSE and getattr(st, "st_reparse_tag", 0) & SURROGATE)


def is_link(entry):
    """os.scandir 항목. 못 읽으면 안전하게 연결로 봄"""
    try:
        return entry.is_symlink() or is_link_st(entry.stat(follow_symlinks=False))
    except OSError:
        return True


def online_only(st):
    return bool(st.st_file_attributes & ONLINE)
