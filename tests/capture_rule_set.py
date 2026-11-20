# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""A synthetic sentence set for the capture rules (design R2 stage C3 completion criterion): sentences a rule should
catch (``POSITIVE``, with the rule) and sentences it should not (``NEGATIVE``, with why), Korean and English, more
than half of the Korean in casual speech (반말·음슴체). Made up for the tests; not from any conversation."""

from __future__ import annotations

_TOPICS_KO = ["다크 모드", "탭 들여쓰기", "VS Code", "회의록 정리", "커밋 메시지", "SQLite", "한국어 답변", "짧은 답변",
              "금요일 배포", "마크다운 메모"]
_TOPICS_EN = ["dark mode", "tabs", "VS Code", "short answers", "SQLite", "Korean answers"]

POSITIVE: list[tuple[str, str]] = [
    # R1
    ("내 생일은 3월 14일이야, 기억해 줘", "R1"), ("회의는 매주 화요일이라는 거 잊지 마", "R1"),
    ("커밋 메시지는 영어로 쓴다는 거 기억해", "R1"), ("배포 창은 금요일 오후라는 거 메모해 둬", "R1"),
    ("이 저장소는 main 브랜치만 쓴다고 적어 둬", "R1"), ("Remember that I deploy only on Fridays.", "R1"),
    ("Keep in mind that the API runs on port 8080.", "R1"), ("내 노트북은 윈도우 11이라는 거 기억해둬", "R1"),
    ("고양이 이름이 나비라는 거 기억해 놔", "R1"), ("Note for later: the backups live on drive D.", "R1"),
    # R2
    ("앞으로 커밋 메시지는 영어로 써", "R2"), ("앞으로 답변은 한국어로 해", "R2"), ("절대 force push 하지 마", "R2"),
    ("이제부터 테스트 결과는 표로 정리해줘", "R2"), ("항상 변경 이유를 같이 적어야 해", "R2"),
    ("매번 설명 길게 하지 마", "R2"), ("기본적으로 PowerShell 명령으로 써", "R2"), ("다음부터 이모지 쓰지 마", "R2"),
    ("반드시 백업부터 하고 지우는 거 금지", "R2"), ("무조건 짧게 답해", "R2"),
    ("From now on answer in Korean.", "R2"), ("Always write the tests before the code.", "R2"),
    # R3
    ("다크 모드는 별로야", "R3"), ("탭은 안 씀", "R3"), ("VS Code가 제일 편함", "R3"), ("짧은 답변이 좋아", "R3"),
    ("긴 설명은 좀 그래", "R3"), ("이모지 넣은 답변은 싫어", "R3"), ("마크다운 표가 더 낫다", "R3"),
    ("회의록은 노션보다 메모장이 편해", "R3"), ("자동 포맷터는 필요 없어", "R3"), ("파이썬은 3.12만 씀", "R3"),
    ("밝은 테마는 불편함", "R3"), ("스페이스 네 칸이 취향임", "R3"), ("I prefer tabs over spaces.", "R3"),
    ("I like short answers with code first.", "R3"), ("I hate long introductions in answers.", "R3"),
    ("I usually write notes in Markdown.", "R3"),
    # R4
    ("릴리스는 금요일로 결정", "R4"), ("v0.5는 12월 30일로 확정함", "R4"), ("저장소는 SQLite로 정했다", "R4"),
    ("Rust 전환은 안 하기로 했어", "R4"), ("로그는 영어로 남기는 걸로", "R4"), ("백업은 열 개까지만 두기로 함", "R4"),
    ("모바일 앱은 빼기로 했다", "R4"), ("We decided to keep the data local only.", "R4"),
    ("We'll go with SQLite for storage.", "R4"), ("Let's stick with Python 3.12 for every service.", "R4"),
    # R4b
    ("v0.5는 12월 30일로 가자", "R4b"), ("수집부터 하는 게 맞을듯", "R4b"), ("Rust는 나중에 하자", "R4b"),
    ("암호화가 먼저인 게 낫겠다", "R4b"), ("화면은 두 칸 배치로 하자", "R4b"), ("이름은 한국어로 짓자 그게 나을듯", "R4b"),
    ("모바일 지원은 빼자", "R4b"), ("설정 화면은 단순하게 가는 게 좋을듯", "R4b"), ("릴리스 노트는 짧게 하자", "R4b"),
    ("알림은 하루 한 번으로 가자", "R4b"), ("검색 결과는 다섯 개만 보여주는 게 맞는 듯", "R4b"),
    ("기본값은 보통 분량으로 하자", "R4b"),
    # R5
    ("나는 서울에 살아", "R5"), ("난 고등학생임", "R5"), ("저는 백엔드 개발자입니다", "R5"), ("나는 주말에 카페에서 일해", "R5"),
    ("제가 쓰는 노트북은 윈도우예요", "R5"), ("난 요즘 일본어 공부하는 중", "R5"), ("나는 왼손잡이야", "R5"),
    ("My name is Minji.", "R5"), ("I am a high school student.", "R5"), ("I live in Busan.", "R5"),
    # R6
    ("이 프로젝트는 SQLite만 쓴다", "R6"), ("목표는 12월 안에 출시하는 것", "R6"), ("원칙은 사용자 데이터는 기기 밖으로 안 나간다", "R6"),
    ("우리는 시험부터 쓰고 고친다", "R6"), ("규칙은 공개 저장소에 비밀값을 절대 안 올리는 것", "R6"),
    ("여기선 커밋 메시지를 영어로 쓴다", "R6"), ("The goal is a release before the end of December.", "R6"),
    ("Our rule is no force push on main.", "R6"), ("This project uses SQLite and Tkinter.", "R6"),
    ("목표는 승인율 50% 넘기기", "R6"),
]

NEGATIVE: list[tuple[str, str]] = []
NEGATIVE += [(f"{topic} 어때?", "question") for topic in _TOPICS_KO]
NEGATIVE += [(f"{topic} 써도 될까", "question") for topic in _TOPICS_KO]
NEGATIVE += [(f"{topic}로 바꿀까", "question") for topic in _TOPICS_KO]
NEGATIVE += [(f"Do you like {topic}?", "question") for topic in _TOPICS_EN]
NEGATIVE += [("왜 이렇게 느린 거야", "question"), ("이거 맞나", "question"), ("빌드 되나", "question"),
             ("이 함수는 뭐야", "question"), ("어떤 게 더 나은지 모르겠는지", "question")]
NEGATIVE += [(f"일단 {topic}로 하자", "one_off") for topic in _TOPICS_KO]
NEGATIVE += [(f"이번만 {topic}는 넘어가자", "one_off") for topic in _TOPICS_KO]
NEGATIVE += [(f"For now just skip {topic}.", "one_off") for topic in _TOPICS_EN]
NEGATIVE += [("오늘만 영어로 답해줘", "one_off"), ("임시로 로그를 꺼 둬", "one_off"), ("잠깐 다른 거 먼저 하자", "one_off")]
NEGATIVE += [("이건 별로야", "this_output"), ("이건 좀 그래", "this_output"), ("그거 싫어", "this_output"),
             ("이 코드 좋네", "this_output"), ("저건 필요 없어", "this_output"), ("방금 거 좋아", "this_output"),
             ("위에 거 별로임", "this_output"), ("이 문장은 별로야", "this_output"), ("그 함수 불편함", "this_output"),
             ("이거 좋더라", "this_output"), ("이건 안 씀", "this_output"), ("그건 낫다", "this_output"),
             ("This one is better.", "this_output"), ("That function is fine.", "this_output"),
             ("The above looks good.", "this_output")]
NEGATIVE += [(f"{verb}보자", "operational") for verb in ("테스트 돌려", "빌드 다시 해", "로그 확인해", "파일 열어",
                                                        "문서 읽어", "버그 고쳐", "다시 실행해")]
NEGATIVE += [(f"{thing} 하자", "operational") for thing in ("커밋", "푸시", "배포", "재시작", "설치", "삭제", "수정")]
NEGATIVE += [("테스트부터 돌리자", "operational"), ("빌드 다시 하자", "operational"), ("로그 다시 확인하자", "operational"),
             ("Let's run the tests.", "operational"), ("Let's push it.", "operational")]
NEGATIVE += [(text, "trivial") for text in ("고마워", "감사합니다", "안녕하세요", "네", "응", "좋아요", "ok", "thanks",
                                            "thank you", "good morning", "hello there", "bye")]
NEGATIVE += [(text, "plain") for text in (
    "오늘 비가 많이 온다", "회의가 세 시에 있었다", "점심은 김밥 먹었음", "어제 늦게 잤어", "빌드가 5분 걸렸다",
    "서버가 잠깐 멈췄었음", "파일이 두 개 바뀌었다", "버스가 늦게 왔어", "주말에 영화 봤음", "커피를 너무 많이 마셨다",
    "새 노트북이 도착했음", "업데이트가 끝났다", "친구가 놀러 왔어", "날씨가 좋네 오늘", "아직 결과 안 나왔음",
    "The build took five minutes.", "It rained all day.", "The meeting ran long.", "My laptop arrived today.",
    "The server restarted twice.", "We had lunch at noon.", "The update finished.", "A friend visited yesterday.",
    "The results are not in yet.", "The file changed twice.")]
NEGATIVE += [(text, "code") for text in (
    "Traceback (most recent call last): File app.py, line 3, in <module>", "src/a.py and src/b.py changed today",
    "config.toml settings.json both updated", "=== 3 passed, 1 failed in 0.52s ===", "{\"status\": \"ok\", \"id\": 7}",
    "C++ -> std::vector<int> v; v.push_back(1);", "## [x] [ ] [x] [ ] ##", "main.py utils.py tests.py",
    "error: cannot find -> {}; [] () <>", "a = b + c * (d - e) / f;")]
NEGATIVE += [(text, "short") for text in ("별로야", "좋아", "탭 안 씀", "가자", "하자", "결정", "싫어", "편함")]
NEGATIVE += [(text, "correction_without_memory") for text in (
    "아니, 다크 모드가 더 낫다", "ㄴㄴ 나는 부산에 살아", "정정, 목표는 1월 출시")]

REPLY_CASES = {
    "choice": ["2번", "1번으로", "B안", "두 번째 거", "후자", "option 2", "the second"],
    "agree": ["ㅇㅇ", "ㅇㅋ", "좋아", "그렇게 하자", "그걸로 가자", "진행해", "ok", "sounds good", "lgtm", "go ahead"],
    "none": ["ㄴㄴ", "아니", "잠깐", "보류", "둘 다", "both", "2번 왜?", "이건 왜 이렇게 했어 설명 좀 길게 해줄 수 있어 진짜로 궁금함 ㅋㅋ"],
}

__all__ = ["NEGATIVE", "POSITIVE", "REPLY_CASES"]
