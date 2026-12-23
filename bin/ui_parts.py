# -*- coding: utf-8 -*-
"""4Dir 화면 부품: 줄바꿈 배치(FlowLayout), 앱 아이콘, 색상 테마·설정 파일"""
import os
import json
import logging
from i18n import T   # 화면 문구 번역

from PySide6 import QtCore, QtGui, QtWidgets
from PySide6.QtCore import Qt

log = logging.getLogger("QE.ui")
BIN_DIR = os.path.dirname(os.path.abspath(__file__))
from datadir import DATA_DIR  # 0.9.114 스토어판이면 사용자 폴더
SETTINGS_FILE = os.path.join(DATA_DIR, "4Dir_settings.json")


# ================================================================ 설정 (색상·즐겨찾기 바 펼침·항상 위) — 세션과 무관한 전역 설정
# 색: "#rrggbbaa" (aa = 알파, ff=불투명). (설명, 밝은 테마 기본, 어두운 테마 기본)
THEME_KEYS = {
    "win_bg":   (T("창 바탕 (칸 사이 간격)"), "#eef1f4ff", "#17191cff"),
    "top_bg":   (T("상단 메뉴·즐겨찾기 바"), "#fafbfcff", "#24272bff"),
    "head_bg":  (T("칸 머리줄 (주소줄)"), "#f6f8faff", "#26292eff"),
    "tab_row":  (T("탭 줄 바탕"), "#eaeef2ff", "#1f2226ff"),
    "tab":      (T("선택 안 된 탭"), "#dfe4eaff", "#2e3238ff"),
    "status":   (T("칸 아래 상태줄"), "#f6f8faff", "#26292eff"),
    "side_bg":  (T("탐색 창 (사이드바)"), "#fafbfcff", "#1e2023ff"),
    "accent":   (T("선택된 칸 테두리"), "#2f7de1ff", "#3d8bf0ff"),
    "border":   (T("칸 테두리"), "#c3cad2ff", "#3a3f46ff"),
    # 윈도우 11 기본 스타일의 선택색은 너무 옅어 안 보였음(10/2 사용자 지적) → 탐색기와 비슷한 하늘색, 다른 칸 선택도 보이게
    "sel":      (T("선택한 항목"), "#cce8ffff", "#2f5f9eff"),
    "sel_off":  (T("선택한 항목 (다른 칸)"), "#dde5eeff", "#3a4656ff"),
    "sel_border": (T("선택한 항목 테두리"), "#3f94dcff", "#6a9fe0ff"),
    "sel_border_off": (T("선택한 항목 테두리 (다른 칸)"), "#a7bbd0ff", "#5a6878ff"),
    "hover":    (T("마우스 올린 항목"), "#e5f3ffff", "#2c3138ff"),   # 밝게 = 윈도우 11 탐색기 마우스 올림 색
    # 0.9.166 빌드 4 (이슈 #26 '최종 선택된 칸 외 다른 칸은 배경이 조금 다른 색이면'): 설정 '선택 안 된 칸 바탕 다르게' 켰을 때
    "pane_off": (T("선택 안 된 칸 바탕"), "#e8ecf1ff", "#141517ff"),
}
# 0.9.166 빌드 4 (이슈 #26 'nord 테마도'): Nord 색표(nordtheme.com — Polar Night·Snow Storm·Frost) 로 만든 어두운 테마
NORD_THEME = {"win_bg": "#242933ff", "top_bg": "#2e3440ff", "head_bg": "#3b4252ff", "tab_row": "#2e3440ff", "tab": "#3b4252ff",
              "status": "#3b4252ff", "side_bg": "#2e3440ff", "accent": "#88c0d0ff", "border": "#4c566aff", "sel": "#5e81acff",
              "sel_off": "#434c5eff", "sel_border": "#88c0d0ff", "sel_border_off": "#616e88ff", "hover": "#3b4252ff",
              "pane_off": "#252a33ff"}
NORD = False   # 지금 Nord 테마인지 (main.apply_theme 이 정함)
THEME_DEFAULT = {k: (v[0], v[1]) for k, v in THEME_KEYS.items()}          # (호환) 밝은 테마
THEME_DARK_DEFAULT = {k: (v[0], v[2]) for k, v in THEME_KEYS.items()}
# 색상 설정에 안 나오는 고정색 (테마별)
FIXED = {
    False: {"pane_bg": "#ffffff", "text": "#1f262e", "sub": "#56616d", "tab_text": "#2d3640", "tab_sel": "#ffffff",
            "tab_sel_text": "#000000", "tab_hover": "#f2f4f7", "notice_bg": "#fff3c4", "notice_fg": "#5a4500",
            "crumb_hover": "#e0e0e0", "crumb_press": "#cccccc"},
    True:  {"pane_bg": "#1e1f22", "text": "#dfe3e8", "sub": "#9aa4af", "tab_text": "#c4cad1", "tab_sel": "#1e1f22",
            "tab_sel_text": "#ffffff", "tab_hover": "#383d44", "notice_bg": "#4a3f12", "notice_fg": "#ffe9a6",
            "crumb_hover": "#3d4148", "crumb_press": "#4a4f57"},
    "nord": {"pane_bg": "#2e3440", "text": "#d8dee9", "sub": "#a3acbb", "tab_text": "#c7cfdb", "tab_sel": "#2e3440",
             "tab_sel_text": "#eceff4", "tab_hover": "#434c5e", "notice_bg": "#4a4536", "notice_fg": "#ebcb8b",
             "crumb_hover": "#434c5e", "crumb_press": "#4c566a"},   # 0.9.166 빌드 4 이슈 #26
}


class Settings:
    def __init__(self, path=SETTINGS_FILE):
        self.path = path
        self.data = {"theme": {k: v[1] for k, v in THEME_KEYS.items()},
                     "theme_dark": {k: v[2] for k, v in THEME_KEYS.items()},
                     "theme_nord": dict(NORD_THEME),   # 0.9.166 빌드 4 이슈 #26
                     "dim_inactive": False,   # 0.9.166 빌드 4 이슈 #26: 선택 안 된 칸 바탕을 다른 색으로 (pane_off)
                     "list_full_names": False,   # 0.9.166 빌드 4 토론 #29: 목록 보기에서 긴 이름도 줄이지 않음 (끄면 LIST_MAX_W 에서 …)
                     "theme_mode": "system",  # 화면 테마: system(윈도우 설정 따름) / light / dark
                     "ui_font": "", "ui_font_pt": 0,   # 0.9.133 화면 글꼴(빈칸 = 언어별 기본: 한국어 맑은 고딕) · 글자 크기 pt(0 = 윈도우 기본 9)
                     "dark": False,          # 지금 실제로 어두운지 (theme_mode 로 계산됨)
                     "fav_expanded": True, "on_top": False,
                     "allow_multi": False,   # False = 창 하나만 (다시 실행하면 기존 창을 앞으로)
                     "sysmon": False,        # 상단에 CPU·GPU 사용량 표시 (0.9.165 빌드 2: 기본 끔 — 시작 느림 보고 12/2)
                     "top_hidden": [],       # 0.9.128 상단 도구줄에서 숨긴 항목 키 (Main.top_items)
                     "folder_prev": {"sub": False, "cols": 3},   # 0.9.132 미리보기 창 폴더: 하위 폴더까지·한 줄 칸 수
                     "preview_pane": False,  # 오른쪽 미리보기 창 (v0.9.58, 보기 > 미리보기 창 / Alt+P)
                     "preview_w": 300,       # 미리보기 창 너비 (빌드 18 부터 따로 창 — 처음 크기로만 씀)
                     "preview_geo": "",      # 빌드 18 미리보기 따로 창 위치·크기
                     "preview_top": False,   # 빌드 18 미리보기 창 항상 위
                     "winidx_skip_junk": True,   # 0.9.150 빌드 6 윈도우 색인에 넣을 때 쓸모없는 폴더(Library·.svn·venv…) 빼기
                     "winidx_asked": None,   # 0.9.150 빌드 6 처음 켤 때 '내용 검색 안 되는 곳' 알린 목록 (같으면 다시 안 물음)
                     "preview_bare_win": False,   # 0.9.156 빌드 5 따로 창·오른쪽 칸 미리보기의 '내용만 보기' (칸 미리보기와 따로)
                     "preview_bare": False,   # 0.9.154 빌드 1 미리보기 '내용만 보기' (도구·정보 줄·머리줄 숨김, ◀ ▶ 는 마우스 올릴 때만)
                     "preview_slot": None,   # 0.9.153 토론 #17 미리보기를 놓을 칸 번호 (None = 오른쪽 칸/따로 창)
                     "wheel_rows": 1,              # 0.9.155 토론 #18 휠 한 칸에 움직일 줄 수 (1~10)
                     "smooth_scroll": False,   # 0.9.152 빌드 3 토론 #18 부드러운 스크롤 (휠 한 칸 = 한 줄을 미끄러지듯)
                     "preview_dock": True,   # 0.9.147 미리보기 = 4Dir 창 오른쪽 칸 (탐색기처럼, 끄면 따로 창)
                     "preview_dock_w": 340,  # 0.9.147 오른쪽 칸 폭
                     "prop_cols": [],        # 0.9.147 자세히 보기 윈도우 속성 열 (속성 이름 목록, 예 System.Comment) — main 연결은 아직
                     "prop_col_w": {},       # 0.9.147 속성 열 폭 (속성 이름 → 폭)
                     "breadcrumb": True,     # 주소를 경로 버튼으로 (기본: 경로 버튼, 빈 곳 클릭하면 입력칸)
                     "batch_rename": {},     # 이름 일괄 변경 창의 마지막 입력값
                     "guide_shown": False,   # 처음 실행 때 사용법 창을 보여줬는지
                     "update_check": True,   # 시작할 때 새 버전 확인 (하루 한 번, 버전 정보 파일만 읽음)
                     "update_last": "",      # 마지막으로 확인한 날 (YYYY-MM-DD)
                     "update_skip": "",      # 새 버전 팝업에서 '이 버전 건너뛰기' 누른 버전 (v0.9.62)
                     "resume_after_reboot": True,   # 켜 둔 채 윈도우 종료·재부팅하면 다음 로그인 때 다시 열기 (10/12)
                     "keys": {},             # 바꾼 단축키만 {기능: "Ctrl+X; F7"} (keymap.py)
                     "search_roots": None,   # 검색 범위 [{path, on}] (None = 기본 — 0.9.158: 처음 쓰는 사람은 사용자 폴더만, 이미 색인이 있던 사람은 로컬 NTFS 드라이브. 처음 정할 때 저장됨)
                     "cpu_before_lite": None,   # 0.9.158 빌드 4 가볍게 쓰기 켜기 전 CPU 표시 상태 (끄면 되돌림)
                     "search_index": True,   # 0.9.158 빠른 전체 검색 색인 (끄면 메모리 절약 — 전체 검색은 범위를 직접 훑음, 느림)
                     "chrome_collapsed": False,   # 상단 메뉴줄+즐겨찾기 바 접음 (Ctrl+Shift+M)
                     "keep_favbar": True,         # 메뉴줄을 접어도 즐겨찾기 줄은 남김 (v0.9.75 사용자 의견)
                     "hide_single_tab": False,    # 칸에 탭이 하나뿐이면 탭 줄 숨김 (v0.9.75, 옵션)
                     "mouse": {},                 # 마우스 버튼 지정 {"Ctrl+middle": 기능} — 기본 동작과 다른 것만 (v0.9.83)
                     "folder_size": True,         # 폴더 크기 계산 — 크기 칸 (v0.9.89, 네트워크 드라이브 제외)
                     "select_pattern": "",        # 패턴으로 고르기 마지막 입력 (v0.9.89)
                     "new_tab_dir": "",           # 0.9.162 빌드 6 토론 #23: 새 탭(Ctrl+T·+ 단추)으로 열 폴더 ("" = 지금 폴더, 내 PC, 또는 폴더 경로)
                     "notice_pos": "tr",          # 0.9.166 빌드 2 사용자 12/2 '위가 눈에 잘 띈다' → 기본 위 오른쪽 (전엔 br) · 0.9.162 빌드 8 토론 #25: 알림 자리 br·bl·bc·tr·tc·tl = 칸 위에 떠 있는 상자(칸 안 밀림), bar = 예전 메뉴줄 아래 한 줄
                     "notice_pos_set": False,     # 0.9.166 빌드 2: 사용자가 설정 창에서 알림 자리를 직접 고른 적 있음 (없으면 옛 기본 br 을 tr 로 옮김)
                     "filter_hl": False,          # 0.9.162 빌드 9 토론 #22: 빠른 필터를 강조로 (맞는 이름만 색칠, 나머지도 그대로 보임). 끄면 맞는 것만 보기(예전)
                     "close_confirm": False,      # 0.9.162 빌드 5 토론 #21: 마지막 창을 닫기 단추·Alt+F4 로 닫을 때 '4Dir 를 닫을까요?' (기본 끔)
                     "delete_confirm": False,     # 0.9.138 빌드 4 받은 의견: 삭제할 때 휴지통·영구 삭제·취소 묻기 (기본 끔 = 탐색기와 같게)
                     "auto_refresh": True,        # 0.9.137 빌드 2: 끄면 폴더가 바뀌어도 F5 로만 새로 읽음 (받은 의견 11/13) · 0.9.139 = 다른 프로그램 변경만
                     "auto_resort": True,         # 0.9.139 이슈 11: 끄면 바뀐 것을 반영해도 순서 유지, 새 항목은 맨 아래 (F5·머리글로 정렬)
                     "empty_click_up": False,     # 목록 빈 곳을 더블클릭하면 상위 폴더로 (v0.9.75 옵션, v0.9.82 기본 켬 → 0.9.164 빌드 1 기본 끔: 받은 메일 12/2 "빈 곳 더블클릭 뒤로가기 안 되게")
                     "calc_geo": None, "calc_top": False, "calc_hist": [], "calc_tab": 0, "calc_deg": True, "calc_mode": "", "calc_mem": [], "calc_fx": {}, "calc_conv": {}, "calc_graph": [],   # 0.9.111 계산기
                     "gdrive_auto": True, "gdrive_last": 0, "gdrive_last_name": "", "gdrive_asked": False, "show_favbar": True, "folder_view_memory": True, "preview_detail": False, "preview_menu_hidden": False, "private_mode": False,   # 0.9.114 구글 드라이브 백업 (로그인했을 때만 동작)
                     "show_pane_status": True,    # 0.9.180 이슈 #35: 칸 아래 상태줄(N개 항목·선택함) 보이기
                     "user_buttons": [],          # 0.9.109 사용자 단추 [{name, cmd, args}]
                     "ftp_sites": [],             # 0.9.109 최근 FTP 사이트 (비밀번호 없음)
                     "preview_autoplay": True,    # 빌드 28 미리보기 GIF·동영상 자동 재생 (조작줄 단추)
                     "video_sound": True,         # 빌드 24 미리보기 동영상 소리 (단추로 끄면 기억)
                     "explorer_exts": "",         # 0.9.134 탐색기에게 넘겨 열 확장자 더하기 (기본 목록 main.SCRIPT_EXTS 외에, 띄어 쓰기로 여러 개)
                     "content_search": True,      # 0.9.145 전체 검색에 문서 내용 결과(윈도우 색인) 같이 보기
                     "arc_browse": True,          # 빌드 20 압축 파일을 두 번 누르면 4Dir 안에서 폴더처럼 (끄면 윈도우 연결 프로그램)
                     "columns": [1, 2, 3],        # 자세히 보기에 보일 열 (v0.9.76 머리글 우클릭; 1 수정한 날짜·2 유형·3 크기·5 날짜·6 길이·7 만든 날짜·8 미디어 작성 날짜·9 사진 크기)
                     "side_shared": True,          # v0.9.100 이슈 #3 공용 탐색 창(창 왼쪽 전체 높이) — 켜면 칸별 탐색 창 숨김 · 빌드 18 기본 켬(사용자 11/5)
                     "side_shared_w": 240,         # 공용 탐색 창 폭
                     "side_shared_hidden": False,
                     "memo_on": False,            # v0.9.108 메모 창 (사용자 11/5)
                     "memo_side": "right",        # 메모 창 위치 left / right
                     "memo_w": 280,
                     "memo_geo": "",
                     "cap_copy": True,             # 0.9.173 빌드 1 화면 캡처 (12/8 사용자 'ShareX 처럼 우리툴에 통합'): 찍으면 클립보드에도
                     "cap_edit": True,             # 찍은 뒤 그리기 창(그림 편집) 열기
                     "cap_cursor": False,          # 마우스 커서 같이 찍기
                     "cap_sound": False,           # 찍을 때 소리
                     "cap_prefix": "",             # 파일 이름 앞부분 (빈칸 = 번역된 '캡처')
                     "cap_keys_off": False,        # 캡처 단축키 잠시 끄기
                     "cap_to_pane": False,         # 0.9.173 빌드 9: True = 지금 열린 4Dir 폴더에 저장 · False = 윈도우 스크린샷 폴더
                     "imgedit_last_dir": "",       # 0.9.173 빌드 9: 그리기 창 '다른 이름으로 저장' 이 열릴 폴더 (마지막에 저장한 곳)
                     "ctx_keep_helpers": True,    # 0.9.172 빌드 10 (12/7 사용자 '붙잡아 두기를 옵션으로 넣고 기본체크'): 우클릭 메뉴 도우미(dllhost) 붙잡아 두기 — menukeep
                     "ctx_quick_menu": True,      # 0.9.172 빌드 6 (12/7 사용자 '4dir 만이라도 바로 뜨게 해'): 기본 켬 · 이름 바꿈(빌드 5 의 ctx_quick_first=False 가 저장된 설정을 따르지 않게)     # 0.9.172 빌드 5 (12/7 사용자 '옵션 넣고 꺼라 쓰고 싶은 사람만'): True = 윈도우 메뉴가 0.5초 넘으면 4Dir 메뉴 먼저 (0.9.171 방식)
                     "ctx_menu_wait": False,       # 0.9.171 빌드 1 우클릭: False = 기다리지 않음(윈도우 메뉴가 0.5초 넘으면 4Dir 메뉴 먼저) · True = 예전처럼 다 뜰 때까지 기다림
                     "ctx_ext_off": {},            # 0.9.171 빌드 2 오른쪽 메뉴 항목 끄기 (4Dir 안에서만): {확장 CLSID: 이름}
                     "ctx_text_off": [],           # 0.9.172 빌드 1 우클릭 메뉴 글자로 숨기기 (등록된 명령 등, 4Dir 안에서만): [비교 글자]
                     "ctx_text_seen": {},          # 0.9.172 빌드 1 우클릭 메뉴에 보였던 글자 {비교 글자: 보인 글자} (설정 창 목록용)
                     "stack_sample": True,         # 0.9.171 빌드 1 느린 순간 기록(0.5초 넘게 걸린 일의 네이티브 스택 표본) — 설정 파일에서만 끔. 환경 변수 QE_NO_STACK_SAMPLE=1 도 끔
                     "same_folder_current": False,  # 0.9.124 받은 의견: '다른 칸에 같은 폴더'를 새 탭 대신 다른 칸 지금 탭에서 (기본 새 탭)
                     "side_click_expand": True,
                     "side_pin": False,
                     "view_all": False,           # 0.9.126 사용자 '보기를 전체 통일하고 싶다': 켜면 한 칸에서 보기를 바꾸면 모든 칸·탭·폴더가 같게           # 0.9.124 사용자: 탐색 창 '폴더 고정' — 켜면 폴더를 옮겨도 탐색 창이 따라 펼치지 않음(유니티 잠금처럼)   # 0.9.124 사용자: 탐색 창에서 폴더를 누르면 펼치기 (끄면 이동만)
                     "color_rules": [],           # 0.9.127 빌드 5 파일 색 규칙 (colorrules.py)
                     "last_win_geo": None,        # 0.9.137 빌드 3 마지막에 닫은 4Dir 창 [x, y, w, h, 최대화] — 새 창(Win+E·Ctrl+N)이 그 자리에 (탐색기처럼)
                     "tab_max_rows": 0,           # 0.9.127 여러 줄 탭 최대 줄 수 (0 = 자동, 계속 늘어남)
                     "tab_multirow": True,        # 0.9.123 탭이 넘치면 여러 줄로 (끄면 예전처럼 한 줄 + 좌우 화살표)
                     "multi_rename": "batch",     # 0.9.190 받은 의견: 여러 개 고르고 F2 — "batch"(이름 일괄 변경 창) / "explorer"(이름 (1), (2)…)
                     "vcs_normal": "check",       # 0.9.189 빌드 2 이슈 #38: 변경 없는 항목 표시 — "check"(✓) / "dot"(작은 점) / "hide"
                     "side_favs": "both",         # 0.9.122 받은 의견: 탐색 창 즐겨찾기 — "both"(4Dir 위 + Windows) / "4dir" / "windows"
                     "rename_hide_ext": True,     # 0.9.121 사용자 문의: 이름 바꾸기(F2) 때 확장명은 숨기고 이름만 (확장명은 그대로 붙임)
                     "tooltips": True,            # 빌드 13 사용자: 풍선 도움말 보이기 (설정에서 끔)
                     "memo_top": False,            # 빌드 9: 메모 창 항상 위               # 빌드 8: 메모 창(따로 창) 위치·크기  # v0.9.101 공용 모드인 채로 잠깐 숨김 (☰ 버튼·보기 메뉴·단축키)
                     "ws_slots": {},              # v0.9.98 이슈 #1 지정 1·2 창 구성 이름 {"1": 이름, "2": 이름}
                      "status_col": True,          # v0.9.94 상태 열 (원드라이브 등 동기화 폴더에서만 보임)
                     "lang": None}           # 화면 언어 코드 (None = 윈도우 표시 언어 따름, i18n.py) — 다시 시작하면 적용
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    d = json.load(f)
                for tk in ("theme", "theme_dark", "theme_nord"):
                    self.data[tk].update({k: v for k, v in d.get(tk, {}).items() if k in THEME_KEYS})
                if "theme_mode" not in d and d.get("dark"):   # 0.6.2 이전: 다크 모드 켜둔 사람은 '어둡게' 유지
                    self.data["theme_mode"] = "dark"
                for k in ("theme_mode", "dark", "fav_expanded", "on_top", "allow_multi", "sysmon", "breadcrumb", "keys", "search_roots", "lang", "chrome_collapsed", "batch_rename", "guide_shown", "update_check", "update_last", "update_skip", "resume_after_reboot", "keep_favbar", "show_favbar", "preview_detail", "preview_menu_hidden", "folder_view_memory", "hide_single_tab", "empty_click_up", "auto_refresh", "delete_confirm", "columns", "mouse", "folder_size", "select_pattern", "status_col", "ws_slots", "side_shared", "side_shared_w", "side_shared_hidden", "memo_on", "memo_side", "memo_w", "memo_geo", "memo_top", "preview_pane", "preview_w", "preview_geo", "preview_top", "preview_dock", "preview_dock_w", "smooth_scroll", "wheel_rows", "preview_slot", "preview_bare", "preview_bare_win", "prop_cols", "prop_col_w", "tooltips", "arc_browse", "video_sound", "preview_autoplay", "user_buttons", "ftp_sites", "calc_geo", "calc_top", "calc_hist", "calc_tab", "calc_deg", "calc_mode", "calc_mem", "calc_fx", "calc_conv", "calc_graph", "gdrive_auto", "gdrive_last", "gdrive_last_name", "gdrive_asked", "private_mode", "rename_hide_ext", "side_favs", "tab_multirow", "tab_max_rows", "last_win_geo", "color_rules", "same_folder_current", "side_click_expand", "side_pin", "view_all", "top_hidden", "folder_prev", "ui_font", "ui_font_pt", "explorer_exts"):   # 0.9.122: rename_hide_ext 가 빠져 다시 켜면 늘 켜짐이던 것 고침
                    if k in d:
                        self.data[k] = d[k]
                # 0.9.158: 위 목록에 빠진 키(content_search·winidx_asked·winidx_skip_junk·auto_resort)는 다시 켜면 기본값으로 돌아갔음
                #   → 기본값에 있는 키는 모두 불러옴 (새 키를 목록에 안 넣어도 저장·복원되게)
                for k in self.data:
                    if k not in ("theme", "theme_dark", "theme_nord") and k in d:
                        self.data[k] = d[k]
                # 0.9.166 빌드 2: 옛 기본값(아래 오른쪽)이 저장만 된 것이면 새 기본(위 오른쪽)으로 — 직접 고른 사람은 그대로
                if self.data.get("notice_pos") == "br" and not d.get("notice_pos_set"):
                    self.data["notice_pos"] = "tr"
                    log.info("알림 자리 옛 기본 br → 새 기본 tr")
            except Exception:
                log.exception("설정 파일 깨짐 → 기본값")

    def theme_key(self):
        if self.data.get("theme_mode") == "nord":   # 0.9.166 빌드 4
            return "theme_nord"
        return "theme_dark" if self.data["dark"] else "theme"

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    def __getitem__(self, k):
        return self.data[k]

    def __setitem__(self, k, v):
        self.data[k] = v
        self.save()


def css(c):
    """#rrggbbaa → rgba(r,g,b,a) (스타일시트용)"""
    q = qcolor(c)
    return f"rgba({q.red()},{q.green()},{q.blue()},{q.alpha()})"


def qcolor(c):
    c = c.lstrip("#")
    if len(c) == 8:
        return QtGui.QColor(int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), int(c[6:8], 16))
    return QtGui.QColor("#" + c)


def hexa(q):
    return "#{:02x}{:02x}{:02x}{:02x}".format(q.red(), q.green(), q.blue(), q.alpha())


_ORIG = {}


def system_dark():
    """윈도우 설정 > 개인 설정 > 색 > '앱 모드'가 어둡게인지 (읽기만 함)"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def fixed(dark):
    """고정색 (테마별) — 0.9.166 빌드 4: Nord 이면 Nord 고정색"""
    return FIXED["nord"] if dark and NORD else FIXED[bool(dark)]


_NORD_PAL = {"Window": "#3b4252", "WindowText": "#d8dee9", "Base": "#2e3440", "AlternateBase": "#333a47", "ToolTipBase": "#3b4252",
             "ToolTipText": "#eceff4", "Text": "#d8dee9", "Button": "#3b4252", "ButtonText": "#d8dee9", "BrightText": "#ffffff",
             "Highlight": "#5e81ac", "HighlightedText": "#eceff4", "Link": "#88c0d0", "PlaceholderText": "#7b88a1",
             "Mid": "#4c566a", "Dark": "#242933", "Light": "#4c566a"}


def apply_palette(app, dark):
    """목록·입력칸·메뉴 등 기본 위젯 색. 다크 = Fusion 스타일 + 어두운 팔레트, 밝게 = 원래대로 (0.9.166 빌드 4: Nord 팔레트)"""
    if "style" not in _ORIG:
        _ORIG["style"] = app.style().name()
        _ORIG["palette"] = QtGui.QPalette(app.palette())
    if not dark:
        app.setStyle(_ORIG["style"])
        app.setPalette(_ORIG["palette"])
        return
    app.setStyle("Fusion")
    P, C = QtGui.QPalette, QtGui.QColor
    p = P()
    for role, col in ((P.Window, "#26292e"), (P.WindowText, "#dfe3e8"), (P.Base, "#1e1f22"), (P.AlternateBase, "#25272b"),
                      (P.ToolTipBase, "#2e3238"), (P.ToolTipText, "#e6e6e6"), (P.Text, "#dfe3e8"), (P.Button, "#2e3238"),
                      (P.ButtonText, "#dfe3e8"), (P.BrightText, "#ffffff"), (P.Highlight, "#2f6fd0"),
                      (P.HighlightedText, "#ffffff"), (P.Link, "#6aa9ff"), (P.PlaceholderText, "#7d868f"), (P.Mid, "#3a3f46"),
                      (P.Dark, "#15171a"), (P.Light, "#3a3f46")):
        p.setColor(role, C(col))
    if NORD:
        for name, col in _NORD_PAL.items():
            p.setColor(getattr(P, name), C(col))
    for role in (P.Text, P.WindowText, P.ButtonText):
        p.setColor(P.Disabled, role, C("#616e88" if NORD else "#6b737c"))
    app.setPalette(p)


def build_style(t, dark=False, dim=False):
    t = dict(t)
    t.setdefault("pane_off", THEME_KEYS["pane_off"][2 if dark else 1])
    T = {k: css(v) for k, v in t.items()}
    F = fixed(dark)
    # 0.9.166 빌드 4 이슈 #26: 선택 안 된 칸 바탕 (설정에서 켬)
    dim_css = (f"#pane[active=\"false\"] QTreeView, #pane[active=\"false\"] QListView {{ background:{T['pane_off']}; }}\n" if dim else "")
    return f"""
QMainWindow, #central {{ background:{T['win_bg']}; }}
#topBar {{ background:{T['top_bg']}; border:none; border-bottom:1px solid {T['border']}; spacing:2px; padding:1px 4px; }}
#favPanel {{ background:{T['top_bg']}; border-bottom:1px solid {T['border']}; }}
#favLabel {{ color:{F['sub']}; font-weight:bold; }}
#favPanel QToolButton {{ padding:1px 4px; }}
#notice {{ background:{F['notice_bg']}; border:1px solid #e0b84a; border-radius:3px; padding:2px 8px; color:{F['notice_fg']}; }}
#noticeBox[float="true"] {{ background:{F['notice_bg']}; border:1px solid #e0b84a; border-radius:5px; }}
#noticeBox[float="true"] #notice {{ border:none; background:transparent; }}
#noticeAct {{ background:#1a73e8; color:white; border:none; border-radius:3px; padding:3px 12px; font-weight:bold; }}
#noticeAct:hover {{ background:#1765cc; }}
#noticeAct2 {{ background:{F['notice_bg']}; color:{F['notice_fg']}; border:1px solid #e0b84a; border-radius:3px; padding:2px 10px; }}
#noticeAct2:hover {{ border-color:#1a73e8; color:#1a73e8; }}
#pane {{ background:{F['pane_bg']}; border:1px solid {T['border']}; }}
#pane[active="true"] {{ border:2px solid {T['accent']}; }}
#paneHead {{ background:{T['head_bg']}; border-bottom:1px solid {T['border']}; }}
#tabRow {{ background:{T['tab_row']}; border-bottom:1px solid {T['border']}; }}
QTabBar::tab {{ background:{T['tab']}; color:{F['tab_text']}; border:1px solid {T['border']}; border-bottom:none;
               padding:3px 8px; margin-right:2px; border-top-left-radius:4px; border-top-right-radius:4px; min-width:60px; }}
QTabBar::tab:selected {{ background:{F['tab_sel']}; color:{F['tab_sel_text']}; font-weight:bold; }}
QTabBar::tab:hover:!selected {{ background:{F['tab_hover']}; }}
#plusTab {{ font-weight:bold; font-size:20px; padding:0 0 2px 0; border-radius:4px; }}
#plusTab:hover {{ background:{F['tab_sel']}; }}
#previewPane {{ background:{F['pane_bg']}; border:1px solid {T['border']}; }}   /* 오른쪽 미리보기 창 (v0.9.58) */
#paneStatus {{ background:{T['status']}; border-top:1px solid {T['border']}; color:{F['sub']}; padding:2px 6px; }}
#sidebar {{ background:{T['side_bg']}; border:none; border-right:1px solid {T['border']}; }}
#topBar QToolButton:hover:!checked, #paneHead QToolButton:hover:!checked, #favPanel QToolButton:hover:!checked {{
    background:{F['crumb_hover']}; border:1px solid transparent; border-radius:4px; }}   /* 마우스 올리면 회색 (10/8 사용자: 눈에 안 띔) */
#topBar QToolButton:pressed, #paneHead QToolButton:pressed, #favPanel QToolButton:pressed {{
    background:{F['crumb_press']}; border:1px solid transparent; border-radius:4px; }}
#layoutPopup {{ background:{F['pane_bg']}; border:1px solid {T['border']}; }}   /* 레이아웃 고르기 창 (v0.9.92) */
#crumbs {{ background:{F['pane_bg']}; border:1px solid {T['border']}; border-radius:2px; }}
#gsearch {{ background:{F['pane_bg']}; border:1px solid {T['border']}; border-radius:3px; padding:2px 4px; }}
#gsearch:focus {{ border:2px solid {T['accent']}; padding:1px 3px; }}   /* 검색칸에 커서 있으면 파란 테두리 (v0.9.70 사용자: 커서만으론 안 보임) */
#crumbs QToolButton {{ padding:0 4px; border:none; border-radius:3px; background:transparent; }}
#crumbs QToolButton:hover {{ background:{F['crumb_hover']}; }}   /* 윈도우 탐색기처럼 마우스 올리면 회색 */
#crumbs QToolButton:pressed {{ background:{F['crumb_press']}; }}
QTreeView::item:hover, QListView::item:hover {{ background:{T['hover']}; }}
QTreeView::item:selected, QListView::item:selected {{ background:{T['sel_off']}; color:{F['text']}; }}
#pane[active="true"] QTreeView::item:selected, #pane[active="true"] QListView::item:selected {{ background:{T['sel']}; color:{F['text']}; }}
QListView::item {{ border-left:1px solid transparent; border-right:1px solid transparent; }}   /* 0.9.188 토론 #37: 고르지 않은 항목도 좌우 1px 테두리(투명) — 고를 때만 테두리가 생겨 글자가 1px 밀리고 폭이 2px 줄어 … 로 잘렸음. 위아래는 가운데 맞춤이라 안 밀림 → 안 넣음(줄 높이 그대로) */
QListView::item:selected {{ border:1px solid {T['sel_border_off']}; }}
#pane[active="true"] QListView::item:selected {{ border:1px solid {T['sel_border']}; }}
QSplitter::handle {{ background:{T['win_bg']}; }}
QSplitter::handle:hover {{ background:#8fb3e6; }}
""" + dim_css


# ================================================================ 줄바꿈 배치 (Qt 예제 FlowLayout 이식)
class FlowLayout(QtWidgets.QLayout):
    def __init__(self, parent=None, spacing=2):
        super().__init__(parent)
        self.items = []
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def itemAt(self, i):
        return self.items[i] if 0 <= i < len(self.items) else None

    def takeAt(self, i):
        return self.items.pop(i) if 0 <= i < len(self.items) else None

    def expandingDirections(self):
        return Qt.Orientations(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._do(QtCore.QRect(0, 0, w, 0), True)

    def setGeometry(self, r):
        super().setGeometry(r)
        self._do(r, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        s = QtCore.QSize()
        for it in self.items:
            s = s.expandedTo(it.minimumSize())
        return s

    def row_height(self):
        return max((it.sizeHint().height() for it in self.items), default=22)

    def _do(self, r, test):
        x, y, line = r.x(), r.y(), 0
        sp = self.spacing()
        for it in self.items:
            if it.widget() is not None and not it.widget().isVisibleTo(it.widget().parentWidget()):
                continue
            sh = it.sizeHint()
            nx = x + sh.width() + sp
            if nx - sp > r.right() and line > 0:
                x, y = r.x(), y + line + sp
                nx = x + sh.width() + sp
                line = 0
            if not test:
                g = QtCore.QRect(QtCore.QPoint(x, y), sh)
                pw = self.parentWidget()
                if pw is not None and pw.layoutDirection() == Qt.RightToLeft:   # 0.9.162 오른쪽→왼쪽 화면: 오른쪽부터 채움
                    g.moveLeft(r.x() + r.right() - g.right())
                it.setGeometry(g)
            x = nx
            line = max(line, sh.height())
        return y + line - r.y()


# ================================================================ 앱 아이콘 (4분할 창 — 코드로 그림)
def app_icon():
    icon = QtGui.QIcon()
    for s in (16, 20, 24, 32, 48, 64, 128, 256):
        pm = QtGui.QPixmap(s, s)
        pm.fill(Qt.transparent)
        p = QtGui.QPainter(pm)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        m = max(1, s // 16)
        rad = max(2, s // 8)
        outer = QtCore.QRectF(m, m, s - 2 * m, s - 2 * m)
        p.setPen(Qt.NoPen)
        p.setBrush(QtGui.QColor("#24425f"))
        p.drawRoundedRect(outer, rad, rad)
        g = max(1, s // 16)           # 칸 사이 간격
        inner = outer.adjusted(g * 1.5, g * 1.5, -g * 1.5, -g * 1.5)
        cw, ch = (inner.width() - g) / 2, (inner.height() - g) / 2
        cols = ["#ffc845", "#4fa3f7", "#5ccf8a", "#f27c6b"]   # 폴더 노랑 + 파랑·초록·주황
        for i in range(4):
            cx = inner.x() + (i % 2) * (cw + g)
            cy = inner.y() + (i // 2) * (ch + g)
            p.setBrush(QtGui.QColor(cols[i]))
            p.drawRoundedRect(QtCore.QRectF(cx, cy, cw, ch), rad / 2, rad / 2)
            if s >= 24:  # 칸 위쪽 '탭' 줄 느낌
                p.setBrush(QtGui.QColor(255, 255, 255, 110))
                p.drawRect(QtCore.QRectF(cx, cy, cw, max(1.5, ch * 0.22)))
        p.end()
        icon.addPixmap(pm)
    return icon
