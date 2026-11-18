# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""A synthetic Korean and English evaluation set for BIO CE's search and duplicate checks (night 2026-11-19).

Everything here is invented; nothing comes from a real user's memories. It is built the same way on every run
(no randomness), so before-and-after numbers compare exactly.

- ``memories()``: at least 300 memories (title, content, recorded date). Some are written the way people type to
  an AI (casual Korean, 반말), some are formal, some English. About 200 are look-alike distractors that share the
  usual words ("사용자는 …을 선호한다", "The user prefers …").
- ``queries()``: at least 100 searches with the memories that answer them. Some read like a message to an AI (what
  the prompt hook searches with), some like a few keywords (what an AI tool passes to bio_memory_search). Where an
  older and a newer memory say different things about the same thing, only the newer one answers.
- ``pairs()``: at least 100 labelled pairs for the duplicate, merge, and different-fact checks: ``dup`` (the same
  fact said differently), ``same_topic`` (the same thing, a different fact: an update or a conflict), and
  ``different`` (a different topic), including the two v0.4.3 false positives.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Memory:
    key: str
    title: str
    content: str
    recorded_at: str
    kind: str  # "ko" formal, "banmal" casual Korean, "en", or "distractor"

    @property
    def memory_id(self) -> str:
        return f"mem_eval_{self.key}"


@dataclass(frozen=True)
class Query:
    text: str
    relevant: tuple[str, ...]  # memory keys
    style: str  # "prompt" (a message to an AI) or "keywords"
    lang: str  # "ko" or "en"
    note: str = ""  # "recency": only the newer memory answers


@dataclass(frozen=True)
class Pair:
    left: tuple[str, str]  # (title, content)
    right: tuple[str, str]
    label: str  # "dup", "same_topic", "different"
    note: str = ""  # "v043-fp", "banmal", ...


NEW = "2026-10-15T09:00:00Z"
MID = "2026-03-02T09:00:00Z"
OLD = "2024-11-20T09:00:00Z"

# key, title, content, recorded_at, kind
_CORE: tuple[tuple[str, str, str, str, str], ...] = (
    # Korean, formal (as the app's own examples and imports write them)
    ("k_bike", "자전거", "사용자는 주말에 자전거를 타고 한강 공원까지 간다.", MID, "ko"),
    ("k_run", "아침 달리기", "사용자는 매일 아침 30분 달리기를 한다.", MID, "ko"),
    ("k_minutes", "회의록", "사용자는 회의록을 마크다운으로 쓴다.", MID, "ko"),
    ("k_indent", "들여쓰기", "사용자는 들여쓰기에 탭보다 스페이스 네 칸을 선호한다.", MID, "ko"),
    ("k_dark", "사용자는 다크 테마를 선호한다.", "사용자는 다크 테마를 선호한다.", MID, "ko"),
    ("k_korean", "사용자는 한국어 답변을 선호한다.", "사용자는 한국어 답변을 선호한다.", MID, "ko"),
    ("k_cat", "고양이", "사용자는 고양이 두 마리를 키운다. 이름은 보리와 쌀이다.", MID, "ko"),
    ("k_coffee", "커피", "사용자는 오후 3시 이후에는 커피를 마시지 않는다.", MID, "ko"),
    ("k_allergy", "알레르기", "사용자는 땅콩 알레르기가 있다.", MID, "ko"),
    ("k_deploy", "배포 요일", "팀은 금요일에는 배포하지 않는다.", MID, "ko"),
    ("k_review", "코드 리뷰", "모든 PR은 리뷰어 두 명의 승인이 필요하다.", MID, "ko"),
    ("k_db", "데이터베이스", "기억 저장소는 SQLite WAL 모드를 쓴다.", MID, "ko"),
    ("k_lunch", "점심", "사용자는 점심으로 샐러드를 자주 먹는다.", MID, "ko"),
    ("k_sleep", "수면", "사용자는 밤 11시에 자고 아침 6시에 일어난다.", MID, "ko"),
    ("k_commute", "출근", "사용자는 지하철 2호선으로 출근한다.", MID, "ko"),
    ("k_book", "독서 목표", "사용자는 한 달에 책 두 권을 읽는 것이 목표다.", MID, "ko"),
    ("k_japanese", "일본어", "사용자는 일본어능력시험 N2를 준비하고 있다.", MID, "ko"),
    ("k_font", "글꼴", "사용자는 코드 글꼴로 D2Coding을 쓴다.", MID, "ko"),
    ("k_commit", "커밋 메시지", "커밋 메시지는 영어 명령형으로 쓴다.", MID, "ko"),
    ("k_test", "시험 규칙", "커밋 전에 데이터 안전 시험 묶음을 돌린다.", MID, "ko"),
    ("k_backup", "백업 보관", "자동 백업은 최근 10쌍만 남긴다.", MID, "ko"),
    ("k_travel", "여행 계획", "사용자는 내년 봄에 교토 여행을 계획하고 있다.", MID, "ko"),
    ("k_birthday", "어머니 생신", "사용자의 어머니 생신은 3월 14일이다.", MID, "ko"),
    ("k_plant", "화분", "사용자는 몬스테라에 일주일에 한 번 물을 준다.", MID, "ko"),
    ("k_music", "작업 음악", "사용자는 작업할 때 로파이 음악을 듣는다.", MID, "ko"),
    ("k_gym", "헬스장", "사용자는 화요일과 목요일에 헬스장에 간다.", MID, "ko"),
    ("k_car", "자동차", "사용자의 차는 2019년식 아반떼다.", MID, "ko"),
    ("k_tea", "차 취향", "사용자는 녹차보다 보리차를 좋아한다.", MID, "ko"),
    ("k_report", "보고서 형식", "주간 보고서는 표 한 장과 세 줄 요약으로 쓴다.", MID, "ko"),
    ("k_glossary", "용어", "화면에서는 '기억'이라는 말을 쓰고 '메모리'라고 쓰지 않는다.", MID, "ko"),
    ("k_hotkey", "단축키", "검색 단축키는 Ctrl+F와 슬래시 키다.", MID, "ko"),
    ("k_server", "서버 정리", "12시간 넘게 쉬는 MCP 서버는 사용자가 요청할 때만 끝낸다.", MID, "ko"),
    ("k_invoice", "청구서", "청구서는 매달 25일에 보낸다.", MID, "ko"),
    ("k_parking", "주차", "회사 주차장은 지하 3층을 쓴다.", MID, "ko"),
    ("k_dentist", "치과", "다음 치과 예약은 12월 3일 오후 4시다.", MID, "ko"),
    ("k_wifi_room", "회의실", "큰 회의실은 7층 701호다.", MID, "ko"),
    ("k_language_school", "영어 회화", "사용자는 화상 영어 회화를 주 2회 듣는다.", MID, "ko"),
    ("k_diet", "식단", "사용자는 저녁에는 탄수화물을 줄인다.", MID, "ko"),
    ("k_mentor", "멘토링", "매달 첫째 주 수요일에 신입 멘토링을 한다.", MID, "ko"),
    ("k_hospital", "건강검진", "사용자는 매년 10월에 건강검진을 받는다.", MID, "ko"),
    # Two-syllable nouns a stemmer could cut wrongly ("영어" → "영", "가을" → "가", "사과" → "사고"; night 2026-11-19)
    ("k_english", "회의 자막", "사용자는 영어로 하는 회의에서 자막을 켠다.", MID, "ko"),
    ("k_autumn", "단풍", "사용자는 가을에 단풍 구경을 간다.", MID, "ko"),
    ("k_apple", "아침 과일", "사용자는 아침마다 사과를 하나 먹는다.", MID, "ko"),
    ("k_village", "할머니 댁", "할머니 댁은 바닷가 마을에 있다.", MID, "ko"),
    # Korean, casual (how people type to an AI)
    ("b_bike_sat", "토요일 자전거", "나 토요일마다 자전거 타", MID, "banmal"),
    ("b_vim", "vim", "나 vim 단축키 쓰는 거 좋아해", MID, "banmal"),
    ("b_emoji", "이모지", "답변에 이모지 쓰지 마", MID, "banmal"),
    ("b_short", "답변 길이", "답은 짧게 해줘, 길면 안 읽어", MID, "banmal"),
    ("b_dog", "강아지", "우리 집 강아지 이름은 콩이야", MID, "banmal"),
    ("b_ramen", "라면", "라면은 신라면만 먹어", MID, "banmal"),
    ("b_overtime", "저녁 회의", "요즘 야근 많아서 저녁 회의는 피하고 싶어", MID, "banmal"),
    ("b_laptop", "컴퓨터", "회사 노트북은 맥북이고 집에선 윈도우 써", MID, "banmal"),
    ("b_browser", "브라우저", "브라우저 탭 많이 열어두는 편이야", MID, "banmal"),
    ("b_sql", "SQL 스타일", "SQL은 키워드 대문자로 써", MID, "banmal"),
    ("b_issue", "이슈 관리", "이슈는 리니어에 올려", MID, "banmal"),
    ("b_americano", "커피 취향", "아메리카노 연하게 마셔", MID, "banmal"),
    ("b_pr_size", "PR 크기", "PR은 작게 쪼개서 올려줘", MID, "banmal"),
    ("b_vacation", "휴가", "12월 넷째 주에 휴가야", MID, "banmal"),
    ("b_speech", "말투", "나한테는 존댓말 말고 반말로 말해", MID, "banmal"),
    ("b_meeting_len", "회의 길이", "회의는 30분 넘기지 마", MID, "banmal"),
    ("b_kimchi", "김치", "김치찌개 제일 좋아해", MID, "banmal"),
    ("b_movie", "영화", "주말엔 넷플릭스로 영화 봐", MID, "banmal"),
    ("b_alarm", "알람", "알람은 세 번 맞춰 놔야 일어나", MID, "banmal"),
    ("b_swim", "수영", "수요일 저녁엔 수영 강습 가", MID, "banmal"),
    ("b_typo", "맞춤법", "맞춤법 틀리면 꼭 고쳐줘", MID, "banmal"),
    ("b_screenshot", "스크린샷", "스크린샷은 바탕화면 말고 캡처 폴더에 저장해", MID, "banmal"),
    ("b_sweet", "단 음식", "단 거 별로 안 좋아해", MID, "banmal"),
    ("b_password", "비밀번호 관리", "비밀번호는 비트워든에 넣어 둬", MID, "banmal"),
    ("b_trip_bus", "고향", "명절엔 고속버스 타고 대구 가", MID, "banmal"),
    # English
    ("e_bike", "Bike", "The user rides a bike on weekends.", MID, "en"),
    ("e_tz", "Time zone", "The user works in KST (UTC+9).", MID, "en"),
    ("e_lint", "Linter", "The project uses ruff for linting.", MID, "en"),
    ("e_diet", "Diet", "The user is vegetarian and avoids fish.", MID, "en"),
    ("e_notes", "Notes app", "The user keeps notes in Obsidian.", MID, "en"),
    ("e_pets", "Pets", "The user has two cats.", MID, "en"),
    ("e_monitor", "Desk setup", "The user has two 27-inch monitors.", MID, "en"),
    ("e_git", "Git workflow", "The team rebases feature branches instead of merging them.", MID, "en"),
    ("e_typing", "Type hints", "All new Python code must have type hints.", MID, "en"),
    ("e_docs", "Docs language", "Public docs are written in English; internal reports in Korean.", MID, "en"),
    ("e_decaf", "Coffee", "The user drinks decaf after noon.", MID, "en"),
    ("e_race", "Running", "The user is training for a 10 km race in April.", MID, "en"),
    ("e_ebook", "Reading", "The user prefers e-books over paper books.", MID, "en"),
    ("e_hike", "Hiking", "The user goes hiking on Bukhansan once a month.", MID, "en"),
    ("e_keyboard", "Keyboard", "The user types on a split ergonomic keyboard.", MID, "en"),
    ("e_standup", "Standup", "Daily standup is at 9:30 and lasts 15 minutes.", MID, "en"),
    ("e_oncall", "On-call", "The user is on call every fourth week.", MID, "en"),
    ("e_theme", "Theme", "The user prefers a dark theme in every editor.", MID, "en"),
    ("e_answer", "Answer language", "Answer the user in Korean unless they write in English.", MID, "en"),
    ("e_spaces", "Indentation", "Use four spaces, never tabs, for indentation.", MID, "en"),
    ("e_wiki", "Wiki", "Design decisions are recorded in the PROGRESS file.", MID, "en"),
    ("e_flight", "Flight", "The user prefers aisle seats on flights.", MID, "en"),
    ("e_budget", "Cloud budget", "The cloud bill must stay under 200 dollars a month.", MID, "en"),
    ("e_backup_drive", "Backups", "Photos are backed up to an external drive every Sunday.", MID, "en"),
    ("e_payday", "Payday", "Salary arrives on the 21st of each month.", MID, "en"),
    ("e_gift", "Gift ideas", "The user's sister collects fountain pens.", MID, "en"),
    ("e_meetingfree", "Focus time", "Wednesday afternoons are kept free of meetings.", MID, "en"),
    ("e_shell", "Shell", "The user works in PowerShell on Windows.", MID, "en"),
    ("e_bug", "Bug reports", "Bug reports need the steps, the expected result, and the actual result.", MID, "en"),
    ("e_naming", "Branch names", "Branch names start with the ticket number.", MID, "en"),
    # Older and newer memories that disagree: only the newer one answers
    ("r_editor_old", "편집기", "사용자는 VS Code를 쓴다.", OLD, "ko"),
    ("r_editor_new", "편집기", "사용자는 이제 VS Code 대신 Neovim을 쓴다.", NEW, "ko"),
    ("r_home_old", "사는 곳", "나 부산 해운대 살아", OLD, "banmal"),
    ("r_home_new", "사는 곳", "나 서울 마포구로 이사했어", NEW, "banmal"),
    ("r_phone_old", "휴대폰", "사용자는 아이폰을 쓴다.", OLD, "ko"),
    ("r_phone_new", "휴대폰", "사용자는 안드로이드 휴대폰으로 바꿨다.", NEW, "ko"),
    ("r_ci_old", "CI", "CI runs on Travis CI.", OLD, "en"),
    ("r_ci_new", "CI", "CI runs on GitHub Actions with Windows runners.", NEW, "en"),
    ("r_meeting_old", "주간 회의", "주간 회의는 매주 화요일 오후 2시에 한다.", OLD, "ko"),
    ("r_meeting_new", "주간 회의", "주간 회의는 매주 월요일 오전 10시에 한다.", NEW, "ko"),
    ("r_budget_old", "마케팅 예산", "이번 분기 마케팅 예산은 300만 원이다.", OLD, "ko"),
    ("r_budget_new", "마케팅 예산", "이번 분기 마케팅 예산은 500만 원이다.", NEW, "ko"),
    ("r_release_old", "Release day", "Releases go out on Fridays.", OLD, "en"),
    ("r_release_new", "Release day", "Releases go out on Tuesdays.", NEW, "en"),
    ("r_python_old", "파이썬 버전", "프로젝트는 파이썬 3.10을 쓴다.", OLD, "ko"),
    ("r_python_new", "파이썬 버전", "프로젝트는 파이썬 3.12를 쓴다.", NEW, "ko"),
    ("r_gym_old", "Gym", "The user goes to the gym on Mondays.", OLD, "en"),
    ("r_gym_new", "Gym", "The user now goes to the gym on Thursdays.", NEW, "en"),
    ("r_standup_old", "스탠드업", "스탠드업은 오전 9시에 한다.", OLD, "ko"),
    ("r_standup_new", "스탠드업", "스탠드업은 이제 오전 9시 30분에 한다.", NEW, "ko"),
)

# query, relevant keys, style, lang, note
_QUERIES: tuple[tuple[str, tuple[str, ...], str, str, str], ...] = (
    # Korean, a message to an AI (the prompt hook searches with its words)
    ("주말에 자전거 타러 가는데 코스 추천해줘", ("k_bike", "b_bike_sat"), "prompt", "ko", ""),
    ("내 달리기 루틴 기억나?", ("k_run",), "prompt", "ko", ""),
    ("회의록 쓸 때 형식 어떻게 하더라", ("k_minutes",), "prompt", "ko", ""),
    ("파이썬 들여쓰기 스페이스 몇 칸으로 할까", ("k_indent",), "prompt", "ko", ""),
    ("편집기 테마 뭐로 설정할까", ("k_dark",), "prompt", "ko", ""),
    ("답변은 어떤 언어로 해야 해?", ("k_korean",), "prompt", "ko", ""),
    ("우리 고양이 이름이 뭐였지", ("k_cat",), "prompt", "ko", ""),
    ("지금 커피 마셔도 될까", ("k_coffee", "b_americano"), "prompt", "ko", ""),
    ("땅콩 들어간 과자 먹어도 돼?", ("k_allergy",), "prompt", "ko", ""),
    ("금요일에 배포해도 괜찮아?", ("k_deploy",), "prompt", "ko", ""),
    ("PR 승인 몇 명 받아야 해", ("k_review",), "prompt", "ko", ""),
    ("저장소 SQLite 저널 모드 뭐야", ("k_db",), "prompt", "ko", ""),
    ("점심 메뉴 추천해줘", ("k_lunch",), "prompt", "ko", ""),
    ("나 보통 몇 시에 일어나?", ("k_sleep",), "prompt", "ko", ""),
    ("출근할 때 뭐 타고 가지", ("k_commute",), "prompt", "ko", ""),
    ("이번 달 독서 목표 얼마나 남았지", ("k_book",), "prompt", "ko", ""),
    ("일본어 시험 준비 계획 세워줘", ("k_japanese",), "prompt", "ko", ""),
    ("코딩할 때 쓰는 글꼴 뭐였지", ("k_font",), "prompt", "ko", ""),
    ("커밋 메시지 어떻게 쓰는 게 규칙이야", ("k_commit",), "prompt", "ko", ""),
    ("커밋하기 전에 돌려야 하는 시험 있어?", ("k_test",), "prompt", "ko", ""),
    ("자동 백업 몇 개까지 보관해?", ("k_backup",), "prompt", "ko", ""),
    ("교토 여행 일정 짜줘", ("k_travel",), "prompt", "ko", ""),
    ("어머니 생신이 언제였지", ("k_birthday",), "prompt", "ko", ""),
    ("몬스테라 물 언제 줘야 해", ("k_plant",), "prompt", "ko", ""),
    ("작업할 때 들을 음악 틀어줘", ("k_music",), "prompt", "ko", ""),
    ("이번 주 헬스장 가는 날 알려줘", ("k_gym",), "prompt", "ko", ""),
    ("내 차 몇 년식이더라", ("k_car",), "prompt", "ko", ""),
    ("보리차 끓이는 법 알려줘", ("k_tea",), "prompt", "ko", ""),
    ("주간 보고서 형식 맞춰서 써줘", ("k_report",), "prompt", "ko", ""),
    ("화면에 메모리라고 써도 돼?", ("k_glossary",), "prompt", "ko", ""),
    ("검색 단축키가 뭐였더라", ("k_hotkey",), "prompt", "ko", ""),
    ("쉬고 있는 MCP 서버 정리해도 돼?", ("k_server",), "prompt", "ko", ""),
    ("청구서 보내는 날이 언제지", ("k_invoice",), "prompt", "ko", ""),
    ("회사 주차장 몇 층이야", ("k_parking",), "prompt", "ko", ""),
    ("치과 예약 언제였지", ("k_dentist",), "prompt", "ko", ""),
    ("큰 회의실 몇 호야", ("k_wifi_room",), "prompt", "ko", ""),
    ("영어 회화 수업 일주일에 몇 번 들어?", ("k_language_school",), "prompt", "ko", ""),
    ("저녁 식단 추천해줘", ("k_diet",), "prompt", "ko", ""),
    ("신입 멘토링 언제 하지", ("k_mentor",), "prompt", "ko", ""),
    ("건강검진 예약할 때 됐나", ("k_hospital",), "prompt", "ko", ""),
    ("토요일에 자전거 탈 거야", ("b_bike_sat", "k_bike"), "prompt", "ko", ""),
    ("vim 단축키 설정 도와줘", ("b_vim",), "prompt", "ko", ""),
    ("답변에 이모지 넣어도 돼?", ("b_emoji",), "prompt", "ko", ""),
    ("답변 길게 써도 돼?", ("b_short",), "prompt", "ko", ""),
    ("우리 강아지 이름 뭐였지", ("b_dog",), "prompt", "ko", ""),
    ("라면 하나 끓여 먹을까", ("b_ramen",), "prompt", "ko", ""),
    ("저녁에 회의 잡아도 될까", ("b_overtime",), "prompt", "ko", ""),
    ("집 컴퓨터 운영체제 뭐야", ("b_laptop",), "prompt", "ko", ""),
    ("브라우저 탭 정리하는 법", ("b_browser",), "prompt", "ko", ""),
    ("SQL 키워드는 대문자로 써?", ("b_sql",), "prompt", "ko", ""),
    ("이슈 어디에 올리면 돼", ("b_issue",), "prompt", "ko", ""),
    ("PR 크기는 어느 정도가 좋아", ("b_pr_size",), "prompt", "ko", ""),
    ("내 휴가 언제였지", ("b_vacation",), "prompt", "ko", ""),
    ("나한테 존댓말 써야 해?", ("b_speech",), "prompt", "ko", ""),
    ("회의 시간 얼마나 잡을까", ("b_meeting_len",), "prompt", "ko", ""),
    ("저녁에 김치찌개 끓일까", ("b_kimchi",), "prompt", "ko", ""),
    ("주말에 볼 영화 추천해줘", ("b_movie",), "prompt", "ko", ""),
    ("알람 몇 개 맞출까", ("b_alarm",), "prompt", "ko", ""),
    ("수영 강습 무슨 요일이지", ("b_swim",), "prompt", "ko", ""),
    ("맞춤법 검사해줘", ("b_typo",), "prompt", "ko", ""),
    ("스크린샷 어디에 저장해?", ("b_screenshot",), "prompt", "ko", ""),
    ("디저트로 단 음식 먹을래?", ("b_sweet",), "prompt", "ko", ""),
    ("비밀번호 어디에 저장해 둘까", ("b_password",), "prompt", "ko", ""),
    ("명절에 고향 가는 버스 예매해줘", ("b_trip_bus",), "prompt", "ko", ""),
    # Korean keywords (an AI tool's bio_memory_search)
    ("자전거", ("k_bike", "b_bike_sat"), "keywords", "ko", ""),
    ("들여쓰기 스페이스", ("k_indent",), "keywords", "ko", ""),
    ("다크 테마", ("k_dark",), "keywords", "ko", ""),
    ("한국어 답변", ("k_korean",), "keywords", "ko", ""),
    ("고양이 이름", ("k_cat",), "keywords", "ko", ""),
    ("커피", ("k_coffee", "b_americano"), "keywords", "ko", ""),
    ("알레르기", ("k_allergy",), "keywords", "ko", ""),
    ("배포 금요일", ("k_deploy",), "keywords", "ko", ""),
    ("회의록 마크다운", ("k_minutes",), "keywords", "ko", ""),
    ("강아지", ("b_dog",), "keywords", "ko", ""),
    ("이모지", ("b_emoji",), "keywords", "ko", ""),
    ("반말", ("b_speech",), "keywords", "ko", ""),
    ("영어", ("k_english",), "keywords", "ko", ""),
    ("가을에 어디 갈까", ("k_autumn",), "prompt", "ko", ""),
    ("사과 먹어도 돼?", ("k_apple",), "prompt", "ko", ""),
    ("할머니 마을", ("k_village",), "keywords", "ko", ""),
    # English keywords and messages
    ("weekend bike ride", ("e_bike",), "keywords", "en", ""),
    ("user time zone", ("e_tz",), "keywords", "en", ""),
    ("which linter does the project use", ("e_lint",), "prompt", "en", ""),
    ("book a dinner place, any food restrictions?", ("e_diet",), "prompt", "en", ""),
    ("note taking app", ("e_notes",), "keywords", "en", ""),
    ("cats", ("e_pets",), "keywords", "en", ""),
    ("monitor size", ("e_monitor",), "keywords", "en", ""),
    ("should I rebase or merge this branch", ("e_git",), "prompt", "en", ""),
    ("python type hints", ("e_typing",), "keywords", "en", ""),
    ("what language should the docs be in", ("e_docs",), "prompt", "en", ""),
    ("coffee after lunch", ("e_decaf",), "keywords", "en", ""),
    ("race training plan", ("e_race",), "keywords", "en", ""),
    ("ebook or paper book", ("e_ebook",), "keywords", "en", ""),
    ("hiking this month", ("e_hike",), "keywords", "en", ""),
    ("keyboard", ("e_keyboard",), "keywords", "en", ""),
    ("when is standup", ("e_standup",), "prompt", "en", ""),
    ("on call schedule", ("e_oncall",), "keywords", "en", ""),
    ("editor color theme", ("e_theme",), "keywords", "en", ""),
    ("reply language", ("e_answer",), "keywords", "en", ""),
    ("tabs or spaces for indentation", ("e_spaces",), "prompt", "en", ""),
    ("where are design decisions recorded", ("e_wiki",), "prompt", "en", ""),
    ("book a flight seat", ("e_flight",), "prompt", "en", ""),
    ("cloud budget limit", ("e_budget",), "keywords", "en", ""),
    ("photo backups", ("e_backup_drive",), "keywords", "en", ""),
    ("when does salary arrive", ("e_payday",), "prompt", "en", ""),
    ("gift for my sister", ("e_gift",), "prompt", "en", ""),
    ("can I schedule a meeting on Wednesday afternoon", ("e_meetingfree",), "prompt", "en", ""),
    ("which shell", ("e_shell",), "keywords", "en", ""),
    ("how to write a bug report", ("e_bug",), "prompt", "en", ""),
    ("branch naming", ("e_naming",), "keywords", "en", ""),
    # Only the newer memory answers
    ("요즘 쓰는 편집기 뭐야", ("r_editor_new",), "prompt", "ko", "recency"),
    ("나 사는 곳 어디야", ("r_home_new",), "prompt", "ko", "recency"),
    ("휴대폰", ("r_phone_new",), "keywords", "ko", "recency"),
    ("CI runs on", ("r_ci_new",), "keywords", "en", "recency"),
    ("주간 회의 시간", ("r_meeting_new",), "keywords", "ko", "recency"),
    ("마케팅 예산", ("r_budget_new",), "keywords", "ko", "recency"),
    ("release day", ("r_release_new",), "keywords", "en", "recency"),
    ("파이썬 버전", ("r_python_new",), "keywords", "ko", "recency"),
    ("gym day", ("r_gym_new",), "keywords", "en", "recency"),
    ("스탠드업 몇 시야", ("r_standup_new",), "prompt", "ko", "recency"),
)

# Look-alike distractors: they share the usual words of a preference or a project note, but answer no query.
_KO_PREFERENCES = (
    "노란색", "창가 자리", "종이 달력", "만년필", "등산화", "손글씨 메모", "조용한 카페", "아침 회의", "긴 산책",
    "따뜻한 물", "흑백 사진", "재즈", "클래식 기타", "보드게임", "캠핑", "낚시", "도자기 공예", "수채화",
    "필름 카메라", "가죽 지갑", "원목 책상", "무선 이어폰", "큰 화면", "세로 모니터", "종이책 냄새", "라디오",
    "손편지", "기차 여행", "바다 풍경", "산 풍경", "겨울 바다", "봄 소풍", "가을 단풍", "비 오는 날", "새벽 시간",
    "짧은 낮잠", "따뜻한 조명", "향초", "레몬차", "꿀물",
)
_EN_PREFERENCES = (
    "window seats on trains", "handwritten cards", "jazz playlists", "mechanical pencils", "paper maps",
    "wooden desks", "board games", "long walks", "quiet cafes", "morning light", "film cameras", "warm lighting",
    "sparkling water", "short naps", "city parks", "rainy days", "jigsaw puzzles", "radio dramas", "vinyl records",
    "camping trips", "fresh bread", "green notebooks", "soft pillows", "early dinners", "sunny balconies",
    "crossword puzzles", "slow mornings", "watercolor paints", "train journeys", "local markets", "ceramic mugs",
    "street food", "old movies", "night skies", "garden herbs", "small towns", "lake views", "folk music",
    "open offices", "standing desks",
)
_PROJECTS = (
    "오로라", "바람", "은하", "새벽", "파도", "노을", "구름", "별빛", "달빛", "햇살", "숲길", "강물", "들꽃", "모래",
    "단풍", "눈꽃", "봄비", "여름", "가을", "겨울", "하늘", "바다", "산들", "물결", "등대", "항구", "언덕", "호수",
    "초원", "섬",
)
_EN_PROJECTS = (
    "Aurora", "Breeze", "Comet", "Delta", "Ember", "Falcon", "Garnet", "Harbor", "Iris", "Juniper", "Kestrel",
    "Lumen", "Maple", "Nimbus", "Onyx", "Pebble", "Quill", "Raven", "Sierra", "Tundra", "Umber", "Vale", "Willow",
    "Xenon", "Yarrow", "Zephyr", "Atlas", "Birch", "Cedar", "Dune",
)
_TOPICS = ("pricing", "hiring", "onboarding", "roadmap", "security review", "office move", "vendor contract",
           "survey results", "launch plan", "quarterly goals", "budget review", "support backlog", "design sprint",
           "partner call", "data retention", "team offsite", "accessibility audit", "release notes",
           "customer interviews", "travel policy", "laptop refresh", "printer setup", "holiday schedule",
           "parking permits", "lunch order", "fire drill", "newsletter", "translation", "server patching",
           "analytics review")


def _object_particle(word: str) -> str:
    last = word[-1]
    if "가" <= last <= "힣":
        return "을" if (ord(last) - 0xAC00) % 28 else "를"
    return "를"


def _distractors() -> list[Memory]:
    found: list[Memory] = []
    for index, item in enumerate(_KO_PREFERENCES):
        text = f"사용자는 {item}{_object_particle(item)} 선호한다."
        found.append(Memory(f"d_kopref_{index:03d}", text, text, MID, "distractor"))
    for index, item in enumerate(_EN_PREFERENCES):
        found.append(Memory(f"d_enpref_{index:03d}", "Preference", f"The user prefers {item}.", MID, "distractor"))
    for index, name in enumerate(_PROJECTS):
        found.append(Memory(f"d_koproj_{index:03d}", f"{name} 프로젝트",
                            f"{name} 프로젝트의 마감은 {index % 12 + 1}월 {index % 27 + 1}일이다.", MID, "distractor"))
    months = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
              "November", "December")
    for index, name in enumerate(_EN_PROJECTS):
        found.append(Memory(f"d_enproj_{index:03d}", f"Project {name}",
                            f"Project {name} ships in {months[index % 12]}.", MID, "distractor"))
    for index, topic in enumerate(_TOPICS):
        found.append(Memory(f"d_ennote_{index:03d}", f"Meeting notes {index + 1}",
                            f"Meeting notes: the team discussed the {topic}.", MID, "distractor"))
    for index, topic in enumerate(_TOPICS):
        found.append(Memory(f"d_konote_{index:03d}", f"회의 메모 {index + 1}",
                            f"회의 메모: 팀이 {topic} 건을 이야기했다.", MID, "distractor"))
    return found


def memories() -> list[Memory]:
    core = [Memory(key, title, content, recorded, kind) for key, title, content, recorded, kind in _CORE]
    return core + _distractors()


def queries() -> list[Query]:
    return [Query(text, relevant, style, lang, note) for text, relevant, style, lang, note in _QUERIES]


def _same(text: str) -> tuple[str, str]:
    return (text, text)


# (left, right, label, note). Left and right are (title, content); _same() is the common import shape (the title is
# the text itself).
_PAIRS: tuple[tuple[tuple[str, str], tuple[str, str], str, str], ...] = (
    # --- The two v0.4.3 false positives (must stay "not the same") ---
    (_same("사용자는 다크 테마를 선호한다."), _same("사용자는 한국어 답변을 선호한다."), "different", "v043-fp"),
    (_same("시험용: 사용자는 주말에 자전거를 탄다."), _same("시험용: 사용자는 들여쓰기에 탭보다 스페이스 네 칸을 선호한다."),
     "different", "v043-fp"),
    (_same("시험용: 사용자는 주말에 자전거를 탄다."), _same("시험용: 사용자는 회의록을 마크다운으로 쓴다."),
     "different", "v043-fp"),
    (_same("시험용: 사용자는 주말에 자전거를 탄다."), _same("시험용: 사용자는 아침에 30분 달리기를 한다."),
     "different", "v043-fp"),
    # --- The same fact said differently ---
    (_same("사용자는 주말에 자전거를 탄다."), ("자전거", "나 주말에 자전거 타"), "dup", "banmal"),
    (_same("사용자는 주말에 자전거를 탄다."), _same("사용자는 주말에 자전거를 탄다"), "dup", ""),
    (_same("시험용: 사용자는 주말에 자전거를 탄다."), _same("사용자는 주말에 자전거를 탄다."), "dup", ""),
    (_same("사용자는 회의록을 마크다운으로 쓴다."), _same("사용자는 회의록은 마크다운으로 쓴다."), "dup", ""),
    (_same("사용자는 회의록을 마크다운으로 쓴다."), ("회의록", "회의록은 마크다운으로 써"), "dup", "banmal"),
    (_same("사용자는 다크 테마를 선호한다."), _same("저는 다크 테마를 선호해요."), "dup", "polite"),
    (_same("사용자는 다크 테마를 선호한다."), ("테마", "다크 테마가 좋아"), "dup", "banmal"),
    (_same("사용자는 한국어 답변을 선호한다."), ("답변 언어", "답변은 한국어로 해줘"), "dup", "banmal"),
    (_same("사용자는 한국어 답변을 선호한다."), _same("사용자는 한국어로 된 답변을 선호합니다."), "dup", "polite"),
    (_same("사용자는 들여쓰기에 탭보다 스페이스 네 칸을 선호한다."), ("들여쓰기", "들여쓰기는 탭 말고 스페이스 네 칸으로 해"),
     "dup", "banmal"),
    (_same("사용자는 매일 아침 30분 달리기를 한다."), ("달리기", "나 매일 아침 30분씩 달리기 해"), "dup", "banmal"),
    (_same("사용자는 땅콩 알레르기가 있다."), ("알레르기", "나 땅콩 알레르기 있어"), "dup", "banmal"),
    (_same("사용자는 고양이 두 마리를 키운다."), ("고양이", "고양이 두 마리 키워"), "dup", "banmal"),
    (_same("사용자는 오후 3시 이후에는 커피를 마시지 않는다."), ("커피", "오후 3시 넘으면 커피 안 마셔"), "dup", "banmal"),
    (_same("팀은 금요일에는 배포하지 않는다."), ("배포", "금요일엔 배포 안 해"), "dup", "banmal"),
    (_same("모든 PR은 리뷰어 두 명의 승인이 필요하다."), ("PR 승인", "PR은 리뷰어 두 명이 승인해야 해"), "dup", "banmal"),
    (_same("사용자는 지하철 2호선으로 출근한다."), ("출근", "나 지하철 2호선 타고 출근해"), "dup", "banmal"),
    (_same("사용자는 점심으로 샐러드를 자주 먹는다."), _same("사용자는 점심에 샐러드를 자주 먹는다."), "dup", ""),
    (_same("사용자는 일본어를 공부하고 있다."), ("공부", "요즘 일본어 공부하고 있어"), "dup", "banmal"),
    (_same("사용자는 코드 글꼴로 D2Coding을 쓴다."), ("글꼴", "코드 글꼴은 D2Coding 써"), "dup", "banmal"),
    (_same("커밋 메시지는 영어 명령형으로 쓴다."), _same("커밋 메시지는 영어 명령형으로 작성한다."), "dup", ""),
    (_same("사용자는 녹차보다 보리차를 좋아한다."), ("차", "녹차보다 보리차가 좋아"), "dup", "banmal"),
    (_same("사용자는 화요일과 목요일에 헬스장에 간다."), ("헬스장", "화요일이랑 목요일에 헬스장 가"), "dup", "banmal"),
    (_same("사용자는 작업할 때 로파이 음악을 듣는다."), ("음악", "작업할 땐 로파이 음악 들어"), "dup", "banmal"),
    (_same("사용자는 몬스테라에 일주일에 한 번 물을 준다."), ("화분", "몬스테라는 일주일에 한 번 물 줘"), "dup", "banmal"),
    (_same("답변에 이모지를 쓰지 않는다."), ("이모지", "답변에 이모지 쓰지 마"), "dup", "banmal"),
    (_same("사용자는 짧은 답변을 선호한다."), ("답변 길이", "답은 짧게 해줘"), "dup", "banmal"),
    (_same("사용자의 강아지 이름은 콩이다."), ("강아지", "우리 집 강아지 이름은 콩이야"), "dup", "banmal"),
    (_same("사용자는 서울 마포구에 산다."), ("사는 곳", "나 서울 마포구 살아"), "dup", "banmal"),
    (_same("회의는 30분을 넘기지 않는다."), ("회의 길이", "회의는 30분 넘기지 마"), "dup", "banmal"),
    (_same("사용자는 김치찌개를 가장 좋아한다."), ("김치", "김치찌개 제일 좋아해"), "dup", "banmal"),
    (_same("사용자는 수요일 저녁에 수영 강습에 간다."), ("수영", "수요일 저녁엔 수영 강습 가"), "dup", "banmal"),
    (_same("비밀번호는 비트워든에 보관한다."), ("비밀번호 관리", "비밀번호는 비트워든에 넣어 둬"), "dup", "banmal"),
    (_same("사용자는 VS Code 대신 Neovim을 쓴다."), _same("사용자는 VS Code 대신 Neovim을 사용한다."), "dup", ""),
    (_same("사용자는 밤 11시에 자고 아침 6시에 일어난다."), ("수면", "밤 11시에 자고 아침 6시에 일어나"), "dup", "banmal"),
    (_same("주간 회의는 매주 월요일 오전 10시에 한다."), ("주간 회의", "주간 회의는 매주 월요일 오전 10시야"), "dup", "banmal"),
    (("Bike", "The user rides a bike on weekends."), _same("The user rides a bike on weekends"), "dup", "en"),
    (_same("The user prefers a dark theme."), _same("User prefers the dark theme."), "dup", "en"),
    (("Theme", "The user prefers a dark theme in every editor."), ("Theme", "The user prefers a dark theme in editors."),
     "dup", "en"),
    (_same("The user has two cats."), ("Pets", "The user has two cats at home."), "dup", "en"),
    (_same("Use four spaces, never tabs, for indentation."), _same("Use four spaces for indentation, never tabs."),
     "dup", "en"),
    (_same("The user drinks decaf after noon."), _same("After noon the user drinks decaf."), "dup", "en"),
    (_same("Releases go out on Tuesdays."), ("Release day", "Releases go out every Tuesday."), "dup", "en"),
    (_same("The user is vegetarian and avoids fish."), _same("The user is a vegetarian and does not eat fish."),
     "dup", "en"),
    (_same("The user keeps notes in Obsidian."), ("Notes app", "The user keeps their notes in Obsidian."), "dup", "en"),
    (_same("Answer the user in Korean."), _same("Answer the user in Korean, please."), "dup", "en"),
    # --- The same thing, a different fact (an update or a conflict) ---
    (_same("시험용: 사용자는 주말에 자전거를 탄다."), _same("시험용: 사용자는 토요일마다 자전거를 탄다."), "same_topic", ""),
    (_same("사용자는 주말에 자전거를 탄다."), ("자전거", "나 이제 평일 저녁에 자전거 타"), "same_topic", "banmal"),
    (_same("주간 회의는 매주 화요일 오후 2시에 한다."), _same("주간 회의는 매주 월요일 오전 10시에 한다."), "same_topic", ""),
    (_same("이번 분기 마케팅 예산은 300만 원이다."), _same("이번 분기 마케팅 예산은 500만 원이다."), "same_topic", ""),
    (_same("사용자는 VS Code를 쓴다."), _same("사용자는 이제 VS Code 대신 Neovim을 쓴다."), "same_topic", ""),
    (_same("프로젝트는 파이썬 3.10을 쓴다."), _same("프로젝트는 파이썬 3.12를 쓴다."), "same_topic", ""),
    (_same("사용자는 아이폰을 쓴다."), _same("사용자는 안드로이드 휴대폰으로 바꿨다."), "same_topic", ""),
    (("사는 곳", "나 부산 해운대 살아"), ("사는 곳", "나 서울 마포구로 이사했어"), "same_topic", "banmal"),
    (_same("스탠드업은 오전 9시에 한다."), _same("스탠드업은 이제 오전 9시 30분에 한다."), "same_topic", ""),
    (_same("사용자는 매일 아침 30분 달리기를 한다."), _same("사용자는 매일 아침 한 시간 달리기를 한다."), "same_topic", ""),
    (_same("사용자는 고양이 두 마리를 키운다."), _same("사용자는 고양이 세 마리를 키운다."), "same_topic", ""),
    (_same("다음 치과 예약은 12월 3일 오후 4시다."), _same("다음 치과 예약은 12월 10일 오전 11시다."), "same_topic", ""),
    (_same("자동 백업은 최근 10쌍만 남긴다."), _same("자동 백업은 최근 20쌍만 남긴다."), "same_topic", ""),
    (_same("청구서는 매달 25일에 보낸다."), _same("청구서는 매달 말일에 보낸다."), "same_topic", ""),
    (("회의 길이", "회의는 30분 넘기지 마"), ("회의 길이", "회의는 한 시간까지 괜찮아"), "same_topic", "banmal"),
    (("라면", "라면은 신라면만 먹어"), ("라면", "요즘은 진라면 먹어"), "same_topic", "banmal"),
    (_same("사용자는 화요일과 목요일에 헬스장에 간다."), _same("사용자는 월요일과 수요일에 헬스장에 간다."), "same_topic", ""),
    (_same("큰 회의실은 7층 701호다."), _same("큰 회의실은 8층 802호다."), "same_topic", ""),
    (_same("Releases go out on Fridays."), _same("Releases go out on Tuesdays."), "same_topic", "en"),
    (_same("CI runs on Travis CI."), _same("CI runs on GitHub Actions with Windows runners."), "same_topic", "en"),
    (_same("The user goes to the gym on Mondays."), _same("The user now goes to the gym on Thursdays."),
     "same_topic", "en"),
    (_same("The cloud bill must stay under 200 dollars a month."),
     _same("The cloud bill must stay under 300 dollars a month."), "same_topic", "en"),
    (_same("Daily standup is at 9:30."), _same("Daily standup is at 10:00."), "same_topic", "en"),
    (_same("The user has two 27-inch monitors."), _same("The user has one 32-inch monitor."), "same_topic", "en"),
    # --- A different topic ---
    (_same("사용자는 노란색을 선호한다."), _same("사용자는 창가 자리를 선호한다."), "different", ""),
    (_same("사용자는 만년필을 선호한다."), _same("사용자는 종이 달력을 선호한다."), "different", ""),
    (_same("사용자는 재즈를 선호한다."), _same("사용자는 캠핑을 선호한다."), "different", ""),
    (_same("사용자는 따뜻한 물을 선호한다."), _same("사용자는 따뜻한 조명을 선호한다."), "different", ""),
    (_same("사용자는 겨울 바다를 선호한다."), _same("사용자는 바다 풍경을 선호한다."), "different", ""),
    (_same("사용자는 다크 테마를 선호한다."), _same("사용자는 들여쓰기에 탭보다 스페이스 네 칸을 선호한다."), "different", ""),
    (_same("사용자는 한국어 답변을 선호한다."), _same("사용자는 짧은 답변을 선호한다."), "different", ""),
    (_same("사용자는 주말에 자전거를 탄다."), _same("사용자는 주말에 등산을 간다."), "different", ""),
    (_same("사용자는 주말에 자전거를 탄다."), _same("사용자는 주말에 넷플릭스로 영화를 본다."), "different", ""),
    (("자전거", "나 주말에 자전거 타"), ("달리기", "나 아침에 달리기 해"), "different", "banmal"),
    (("이모지", "답변에 이모지 쓰지 마"), ("답변 길이", "답은 짧게 해줘"), "different", "banmal"),
    (("강아지", "우리 집 강아지 이름은 콩이야"), ("고양이", "우리 집 고양이 이름은 보리야"), "different", "banmal"),
    (("커피 취향", "아메리카노 연하게 마셔"), ("차 취향", "보리차 자주 마셔"), "different", "banmal"),
    (("라면", "라면은 신라면만 먹어"), ("김치", "김치찌개 제일 좋아해"), "different", "banmal"),
    (("휴가", "12월 넷째 주에 휴가야"), ("치과", "12월 3일에 치과 가"), "different", "banmal"),
    (("SQL 스타일", "SQL은 키워드 대문자로 써"), ("커밋 메시지", "커밋 메시지는 영어로 써"), "different", "banmal"),
    (("브라우저", "브라우저 탭 많이 열어두는 편이야"), ("들여쓰기", "들여쓰기는 탭 말고 스페이스로 해"), "different", "banmal"),
    (_same("오로라 프로젝트의 마감은 1월 1일이다."), _same("바람 프로젝트의 마감은 2월 2일이다."), "different", ""),
    (_same("회의 메모: 팀이 pricing 건을 이야기했다."), _same("회의 메모: 팀이 hiring 건을 이야기했다."), "different", ""),
    (_same("팀은 금요일에는 배포하지 않는다."), _same("청구서는 매달 25일에 보낸다."), "different", ""),
    (_same("사용자는 지하철 2호선으로 출근한다."), _same("사용자는 고속버스 타고 대구에 간다."), "different", ""),
    (_same("사용자는 매년 10월에 건강검진을 받는다."), _same("사용자는 매달 첫째 주 수요일에 멘토링을 한다."), "different", ""),
    (_same("모든 PR은 리뷰어 두 명의 승인이 필요하다."), _same("PR은 작게 쪼개서 올린다."), "different", ""),
    (_same("The user prefers jazz playlists."), _same("The user prefers board games."), "different", "en"),
    (_same("The user prefers a dark theme."), _same("The user prefers answers in Korean."), "different", "en"),
    (_same("The user rides a bike on weekends."), _same("The user goes hiking on weekends."), "different", "en"),
    (_same("The user rides a bike on weekends."), _same("Use four spaces, never tabs, for indentation."),
     "different", "en"),
    (_same("Project Aurora ships in January."), _same("Project Breeze ships in February."), "different", "en"),
    (_same("Meeting notes: the team discussed the pricing."), _same("Meeting notes: the team discussed the hiring."),
     "different", "en"),
    (_same("The user has two cats."), _same("The user has two 27-inch monitors."), "different", "en"),
    (_same("The user drinks decaf after noon."), _same("Wednesday afternoons are kept free of meetings."),
     "different", "en"),
    (_same("The user prefers window seats on trains."), _same("The user prefers aisle seats on flights."),
     "different", "en"),
    (_same("Salary arrives on the 21st of each month."), _same("Photos are backed up to an external drive every Sunday."),
     "different", "en"),
    (_same("Branch names start with the ticket number."), _same("Bug reports need the steps and the expected result."),
     "different", "en"),
)


def pairs() -> list[Pair]:
    return [Pair(left, right, label, note) for left, right, label, note in _PAIRS]


__all__ = ["Memory", "Pair", "Query", "memories", "pairs", "queries"]
