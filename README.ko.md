<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
<p align="center"><a href="README.md" lang="en">English</a> · <strong>한국어</strong></p>

<a name="bio-community-edition"></a>
<img src="docs/brand/bio-ce.webp" width="100%" alt="BIO Community Edition — 파란 BIO CE 로고와 겹겹이 쌓인 기억 문서">

<h1 align="center">여러 AI 에이전트가 하나의 기억을 공유합니다.</h1>

<p align="center">
  <strong>BIO Community Edition</strong>을 사용하면 Claude Code, Codex, Claude 데스크톱 앱에서 프로젝트의 결정 사항을 함께 참조할 수 있습니다.
  BIO CE는 기억을 내 Windows PC의 SQLite 파일에 저장합니다.
</p>

<p align="center">
  <a href="https://github.com/stickleetoto/BIO-CE-Public/releases/latest"><strong>Windows용 다운로드</strong></a> ·
  <a href="#setup">설치 안내</a> ·
  <a href="#privacy">데이터 보호</a> ·
  <a href="LICENSE">Apache-2.0</a>
</p>

<p align="center">
  <img src="docs/brand/windows.svg" height="24" alt="Windows 11 x64">
  <img src="docs/brand/storage.svg" height="24" alt="SQLite와 FTS5 검색">
  <img src="docs/brand/mcp.svg" height="24" alt="표준 입출력 방식의 MCP 연결">
</p>

**[v1.2.0 변경 사항](RELEASE_NOTES_v1.2.0.md)** · [다른 AI 도구 연결](#other-ai-tools) ·
[공간별 검색](#search-across-spaces) · [업데이트](https://github.com/stickleetoto/BIO-CE-Public/blob/v1.2.0/docs/desktop-installation.md#update)

이제 로컬 stdio MCP 서버를 실행할 수 있는 다른 AI 도구도 연결할 수 있습니다.
여러 공간의 검색 결과를 한 번에 정렬하거나 지정한 공간 안에서만 찾을 수 있습니다.
[v1.1.2 보안 수정 사항](RELEASE_NOTES_v1.1.2.md)도 포함됩니다.

**1.3.0은 배포를 중단했습니다.** 현재 버전은 1.2.0입니다. 이미 1.3.0을 설치했다면 [먼저 확인할 내용](#installed-1-3-0)을 읽어 주세요.

## 다른 AI로 작업 이어가기

우리 팀은 왜 SQLite를 선택했을까요? 가상의 프로젝트 **Atlas**를 예로 들어 보겠습니다.
먼저 [두 도구를 연결](#connect)하고 Atlas라는 프로젝트 공간을 만드세요.
Claude Code에는 이 공간에 기억을 저장할 권한을, Codex에는 같은 공간을 읽을 권한을 줍니다.

<img src="docs/brand/memory-flow.svg" width="100%" alt="옥상에 앉은 픽셀 아트 고양이 두 마리가 Claude Code와 Codex가 BIO CE를 통해 프로젝트 결정을 공유하는 과정을 보여 줍니다.">

1. **Claude Code에 이유를 알려 주세요.** “BIO CE의 Atlas 공간에 기억해 줘. 현장 노트북이 인터넷 없이도 작동해야 해서 SQLite를 선택했어.”
2. **BIO CE에서 Atlas를 여세요.** 저장된 기억에 선택 이유가 적혀 있는지, 작성자가 Claude Code로 표시되는지 확인하세요.
3. **Codex에서 새 대화를 열고 물어보세요.** “BIO CE의 Atlas 공간을 찾아봐. 우리가 SQLite를 선택한 이유가 뭐였지?”

답변과 저장된 이유를 비교해 보세요. 각 도구는 언제 BIO CE를 호출할지 스스로 결정합니다.
기억이 보이지 않으면 **연결(Connections)** 화면에서 도구의 연결 모드와 공간 접근 권한을 확인하세요.

## 기억 관리하기

- <img src="docs/brand/space.svg" width="16" alt=""> **프로젝트 공간**에 결정 사항을 모으고 작업 폴더를 연결할 수 있습니다.
  AI 도구는 프로젝트 공간을 만들고 기억을 옮길 수 있습니다. 모든 대화에서 사용할 공간을 지정하거나 기본으로 꺼져 있는 개인 공간을 켜는 일은 사용자만 할 수 있습니다.
- <img src="docs/brand/history.svg" width="16" alt=""> **변경 이력**에서 각 버전의 작성자를 확인하고 이전 버전으로 되돌리거나 철회한 기억을 복원할 수 있습니다.
  특정 기간에 한 도구가 남긴 변경도 취소할 수 있습니다. 잘못된 기억으로 표시하면 사용자가 문제를 해결할 때까지 연결된 모든 AI 도구가 그 기억을 불러오지 않습니다.
  읽기 권한이 있는 도구가 다음 대화에서 그 기억에 관해 물어볼 수 있습니다.
- <img src="docs/brand/save.svg" width="16" alt=""> **백업과 내보내기**를 지원합니다. BIO CE는 복원 전에 백업을 검사하고 위험한 변경에 앞서 자동으로 백업합니다.
  가져오기를 취소하거나 웹 채팅에 쓸 맥락을 복사할 수도 있습니다.

<a name="search-across-spaces"></a>

### 공간별 검색

- **공간을 지정하지 않으면** 해당 연결이 읽을 수 있는 공간의 결과를 모아 관련도순으로 정렬합니다. 개인 공간은 제외합니다.
  빈 이름이나 공백만 입력한 경우도 같습니다. 각 결과에는 공간 이름이 표시됩니다.
- **공간을 지정하면** 그 공간 안에서만 찾습니다. 일치하는 기억이 없으면 다른 허용 공간의 일치 건수를 확인할 수 있습니다.
  필요하면 공간을 지정하지 않고 다시 검색하세요. **개인 공간을 검색하려면 읽기 권한이 있고 해당 공간을 명시해야 합니다.**
- 검색 색인을 함께 쓰기 때문에 읽기 권한이 없는 공간의 변경도 허용된 결과의 순서에 영향을 줄 수 있습니다.
  [검색 순위에 관해 확인된 범위](https://github.com/stickleetoto/BIO-CE-Public/blob/v1.2.0/docs/known-limitations.md#v12-120)를 참고하세요.
- 잘못됐다고 표시한 기억을 먼저 제외한 다음 결과 수 제한을 적용합니다.
  검색은 단어를 기준으로 하며 제목과 일치하면 가중치를 더 주고, 최근에 변경된 기억을 조금 우선합니다.

<a name="setup"></a>

## Windows 11 x64에 설치하기

1. [v1.2.0 릴리스](https://github.com/stickleetoto/BIO-CE-Public/releases/tag/v1.2.0)에서
   `BIO-CE-Setup-v1.2.0.exe`와 `SHA256SUMS.txt`를 함께 받으세요.
   [최신 릴리스](https://github.com/stickleetoto/BIO-CE-Public/releases/latest)가 더 새 버전이면 그 버전의 파일명과 해시 목록을 사용하세요.
2. 다운로드 폴더에서 PowerShell을 열고 아래 명령으로 설치 파일을 확인하세요.

   ```powershell
   Get-FileHash -Algorithm SHA256 .\BIO-CE-Setup-v1.2.0.exe
   ```

   출력된 해시 전체를 `SHA256SUMS.txt`의 해당 설치 파일 값과 비교하세요. **일치하지 않으면 실행하지 마세요.**

   설치 파일에 **코드 서명이 없어** SmartScreen이 알 수 없는 게시자 경고를 표시할 수 있습니다. Windows 보호 기능은 켜 두세요.
3. 해시를 확인한 설치 파일을 실행하세요. 현재 Windows 계정에 설치되며 관리자 권한이나 별도의 Python 및 Git 설치가 필요하지 않습니다.
   앱 화면은 Windows 11에 포함된 Microsoft Edge WebView2 런타임을 사용합니다.
4. 시작 메뉴에서 **BIO CE**를 열고 데이터 안내를 읽으세요. 처음 설치하면 빈 `%LOCALAPPDATA%\BIO-CE` 폴더가 생깁니다.
   안내에 동의하면 설정과 데이터베이스가 생성됩니다. 동의 전에 창을 닫으면 새 폴더는 비어 있습니다.

BIO CE를 다시 실행하면 기존 창이 앞으로 나옵니다. 설치 폴더 선택, 첫 실행, v0.4에서 이전하는 방법은
[상세 설치 안내](https://github.com/stickleetoto/BIO-CE-Public/blob/v1.2.0/docs/desktop-installation.md)를 참고하세요.

<a name="connect"></a>

## 연결과 데이터 관리

**Claude Code, Codex, Claude 데스크톱 앱**은 먼저 사용할 도구를 설치하세요.
명령줄 도구는 `claude --version` 또는 `codex --version`으로 설치 여부를 확인할 수 있습니다.
Claude 데스크톱 앱은 완전히 종료한 상태에서 연결 설정을 바꾸세요.

**연결** 화면에서 도구 옆의 **연결**을 선택하세요. 처음에는 여러 도구를 한꺼번에 연결할 수도 있습니다.
변경 사항을 검토하고 승인하면 BIO CE가 도구 설정을 백업한 뒤 `bio-ce` MCP 항목을 추가합니다.
지원하는 도구에는 기억을 불러오는 훅과 사용 지침도 추가합니다. 도구를 다시 시작하세요.
**해제**를 선택하면 BIO CE가 추가한 항목만 제거됩니다.

새 연결은 보통 **자동 기억**으로 시작합니다. 내장 도구의 승인 설정이 실패하면 **읽기 전용**으로 남을 수 있습니다.
연결 카드에서 모드를 확인하고 도구마다 **읽기 전용** 또는 **일시 중지**를 선택할 수 있습니다.
자세한 설정과 훅 승인 방법은 [Auto Memory](https://github.com/stickleetoto/BIO-CE-Public/blob/v1.2.0/docs/auto-memory.md)와 [Codex 지원 문서](docs/codex-support.md)를 참고하세요.

<a name="other-ai-tools"></a>

### 다른 AI 도구 연결

1. 로컬 stdio MCP 서버를 실행할 수 있는 도구라면 **연결 → 다른 AI 도구 → 연결 만들기…**를 선택하고 이름을 입력하세요.
2. 해당 도구에 맞는 JSON이나 TOML 설정 또는 명령줄과 환경 변수를 그 도구의 설정에 직접 붙여 넣으세요.
   **비밀 토큰이 들어 있는 설정은 한 번만 표시됩니다.** 대화나 오류 신고에 공유하지 마세요.
   Windows 클립보드 기록 또는 동기화를 사용하면 복사한 토큰이 남을 수 있습니다.
   BIO CE는 이 도구의 설정 파일을 직접 수정하지 않으며 훅, 기억 스킬, 도구 승인 항목도 추가하지 않습니다.
3. 설정을 잃어버렸다면 같은 연결 카드에서 **토큰 다시 만들기**를 선택하고 도구의 설정을 새 값으로 바꾸세요.
   이미 실행 중인 서버에서도 다음 호출부터 이전 토큰은 거부됩니다. 기존 기억의 작성자 이력은 유지됩니다.

연결 카드에 처음 사용한 프로그램이 표시됩니다. 다른 프로그램이 같은 연결을 사용하면 경고가 뜨며 경고만으로 접근이 차단되지는 않습니다.
연결을 해제하면 **해당 도구의 설정에서 `bio-ce` 항목도 직접 지우세요.**
[수동 설정과 토큰 교체 방법](https://github.com/stickleetoto/BIO-CE-Public/blob/v1.2.0/docs/desktop-installation.md#connect-another-ai-tool)을 참고하세요.

### 업데이트와 제거

**설정 → 백업**에서 먼저 백업하세요. AI 도구와 BIO CE를 종료하고 해시를 확인한 설치 파일을 기존 폴더에 설치한 뒤 새 대화를 시작하세요.
데이터베이스 형식은 그대로입니다. 덮어 설치하면 기존 토큰이 유지되며 같은 폴더에 설치하면 MCP 서버 경로도 바뀌지 않습니다.

제거하려면 Windows **설정 → 앱 → 설치된 앱 → BIO Community Edition → 제거**를 선택하세요.
제거 프로그램은 기본 제공 도구의 연결을 해제하고 **다른 AI 도구**의 토큰을 차단합니다.
수동으로 추가한 `bio-ce` 항목은 각 도구에서 직접 지우세요. 데이터 삭제 질문의 기본값은 **아니요**입니다.
데이터를 유지하면 재설치 후 기존 카드에서 토큰을 다시 만들 수 있습니다.
폴더를 삭제하더라도 저장 장치에서 모든 흔적이 사라지지는 않을 수 있습니다.

<a name="installed-1-3-0"></a>

### 이미 1.3.0을 설치했다면

1.3.0의 프로젝트 인수인계와 기억 대체 기능은 켜지 마세요. 1.2.0은 1.3.0의 업데이트가 아닙니다. 되돌리기 전에 아래 내용을 확인하세요.

- **프로젝트 기능을 켠 적이 있다면** 되돌리지 마세요. **이관한 데이터 폴더를 1.2 등 구판으로 열지 마세요.** 데이터 폴더 전체를 따로 보관하고
  [복구 안내](docs/project-backup-and-recovery.ko.md)를 확인하세요.
- **켠 적이 없다면** 먼저 백업하세요. 1.3.0에서 시작한 **완전히 잊기…**가 남아 있으면 1.3.0에서 끝낸 뒤 1.2.0을 설치하세요.

<a name="privacy"></a>

## 내 기억은 어디에 저장되나요?

**연결한 도구가 읽거나 쓴 기억은 대화에 포함되어 해당 도구의 모델 제공자에게 전송될 수 있습니다.**
BIO CE 자체는 대화를 읽거나 모델을 호출하지 않으며, 기억을 업로드하거나 네트워크 수신 포트를 열지 않습니다.

- 기억, 백업, 내보낸 파일은 암호화되지 않습니다. 연결 토큰은 도구 설정에 평문으로 저장됩니다. 같은 Windows 계정으로 실행되는 다른 프로그램도 이 파일을 읽을 수 있습니다.
- BIO CE는 새 호출마다 연결과 토큰을 확인합니다. 권한을 회수해도 이미 처리 중인 요청이 즉시 중단된다고 보장할 수 없으며, 도구에 전달된 기억을 회수할 수도 없습니다.
- AI 도구는 사용자가 직접 말했거나 확인한 내용이라고 표시해야 기억을 저장할 수 있습니다. BIO CE는 이때 도구의 판단에 의존합니다.
  비밀 정보나 AI를 겨냥한 지시문을 걸러내는 필터도 일부 내용을 놓칠 수 있습니다. 승인된 내용은 즉시 저장되며 거절 횟수는 연결 카드에 표시됩니다.
- 한 연결에서 10분 안에 기억 세 건을 철회하거나 다른 작성자의 기억 다섯 건을 수정하면 사용자가 제한을 풀 때까지 같은 종류의 작업이 중지됩니다.
- 기억을 철회해도 이전 버전은 SQLite에 남습니다. **Forget completely**를 선택하고 확인하면 앱이 데이터베이스와 로그, 제어 파일에서 가능한 범위까지 내용을 지웁니다.
  이전 백업이나 내보낸 파일, 이미 도구에 전달된 사본에는 기억이 남을 수 있습니다.
- SQLite FTS5는 단어를 기준으로 검색합니다. 표현이 다르면 결과에서 빠질 수 있고, 기록이 서로 모순되면 사용자가 판단해야 합니다.
  숨겨진 프로젝트의 이름이나 별칭과 겹쳐 `name_unavailable` 응답이 오면 해당 이름이 이미 사용 중임을 알 수 있습니다.

| 항목 | 기본 위치 |
|---|---|
| 기억 | `%LOCALAPPDATA%\BIO-CE\data\memories.sqlite3` |
| 연결, 공간, AI 활동 | `%LOCALAPPDATA%\BIO-CE\data\control.sqlite3` |
| 설정 | `%LOCALAPPDATA%\BIO-CE\settings.json` |
| 자동 백업 | `%LOCALAPPDATA%\BIO-CE\data\backups` |
| 1.3.0에서 프로젝트 기능을 켤 때 만든 백업 쌍(`before-projects-…`) | `%LOCALAPPDATA%\BIO-CE\backups` |
| AI 도구 설정 백업 | `%LOCALAPPDATA%\BIO-CE\connections\backups` |
| 프로그램 파일 | `%LOCALAPPDATA%\Programs\BIO-CE` |

데이터 폴더를 클라우드 동기화 대상에서 제외하세요. 데이터베이스 파일을 하나씩 복사하면 다른 SQLite 로그가 적용될 수 있습니다.
백업과 복원에는 앱의 **설정 → 백업**을 사용하세요.

**직접 만든 백업은 `data\backups`가 아닌 다른 폴더에 저장하세요.** 이 폴더에서 이름이 `.bio-ce-backup-`으로 시작하는 파일은 BIO CE가 임시 파일로 보고,
15분이 지난 뒤 자동 백업을 만들 때 지웁니다. 복원할 때도 자동 백업부터 만듭니다. 그래서 만든 지 15분이 지난 그런 백업을 고르면 백업이 지워지고 복원도 실패합니다.

<a name="restore-failed"></a>

### 복원이 실패했다고 나오면

**1.2.0에서는 복원이 실패했다고 나와도 기억이 이미 백업의 내용으로 바뀌어 있을 수 있습니다.** 기억 파일을 바꾼 뒤 저장 공간 부족 같은 오류가 나면 생깁니다.
이때 백업에 있던 공간과 틀림 표시는 돌아오지 않아, 표시했던 기억을 AI 도구가 다시 찾거나 고칠 수 있습니다.
복원 직전의 기억은 자동 백업에 있습니다. **바로 다시 시도하지 말고** 아래 순서대로 하세요.

1. AI 도구 사용을 멈추고, 기억을 고치거나 새로 저장하지 마세요.
2. `%LOCALAPPDATA%\BIO-CE\data\backups`에서 **처음 실패한 시각**의 `auto-before-restore-….sqlite3`와 이름이 같은 `.control.sqlite3`를 찾아
   두 파일을 이름 그대로 다른 폴더에 복사하세요. 다시 시도할 때마다 새 자동 백업이 생기고 오래된 것은 지워집니다.
   가장 최근 것을 고르면 이미 바뀐 기억이 들어 있을 수 있습니다.
3. AI 도구와 파일을 쓰는 다른 프로그램을 닫고 저장 공간을 확인한 뒤 BIO CE를 다시 여세요.
4. **기억** 화면에서 내용이 바뀌었는지 확인하세요. 바뀌었다면 **설정 → 백업**에서 **복사해 둔** 기억 파일로 복원하세요. 또 실패해도 같은 복사본을 고르세요.

[보안 경계](docs/security-boundaries.md) · [데스크톱 보안](https://github.com/stickleetoto/BIO-CE-Public/blob/v1.2.0/docs/desktop-security.md) · [알려진 한계](https://github.com/stickleetoto/BIO-CE-Public/blob/v1.2.0/docs/known-limitations.md)

취약점은 [보안 정책](SECURITY.md)에 따라 비공개로 제보해 주세요. 합성 예시만 사용하고 실제 기억, 설정 파일, 토큰은 보내지 마세요.

## 릴리스와 검증 범위

[변경 이력](CHANGELOG.md) · [전체 릴리스](https://github.com/stickleetoto/BIO-CE-Public/releases)

[v1.2.0](RELEASE_NOTES_v1.2.0.md) · [v1.1.2](RELEASE_NOTES_v1.1.2.md) · [v1.1.1](RELEASE_NOTES_v1.1.1.md) ·
[v1.1.0](RELEASE_NOTES_v1.1.0.md) · [v1.0.0](RELEASE_NOTES_v1.0.0.md) · [공개 릴리스 기준](docs/audit/public-release-gates.md)

| 항목 | v1.2.0 확인 범위 |
|---|---|
| Windows 11 x64 | 지원 대상입니다. 자동 설치 시험은 Windows Server 2025에서 진행했습니다. |
| 업데이트와 구버전 복귀 | 1.1.2, 1.1.1, 1.1.0, 1.0.0에서 확인했습니다. 백업 복원과 재설치도 포함합니다. |
| 실제 Codex와 Claude Code 등록 | 설치 시험에서 18단계를 **실행하지 않았습니다(NOT RUN)**. |
| Python과 Git이 없는 PC, 설치본 화면과 내보내기, 배율 125%와 150% | **미검증** |
| Windows 10 | 지원 대상에서 제외되며 설치 여부는 확인하지 않았습니다. |
| 코드 서명 | 서명이 없습니다. 실행 전에 설치기 해시를 확인하세요. |

- [v1.2의 알려진 한계](https://github.com/stickleetoto/BIO-CE-Public/blob/v1.2.0/docs/known-limitations.md#v12-120)에 기록된 **다른 AI 도구**의 실제 사용 사례는 Grok Build 1.0.104 한 가지입니다.
  같은 문서에서 대규모 데이터 검색 비용, 제어 파일 잠금에 따른 지연, 외부 프로그램이 데이터베이스를 덮어쓴 사실을 감지하지 못하는 조건도 확인할 수 있습니다.

## 개발 및 기여

`main` 브랜치에는 배포를 중단한 1.3.0의 소스가 있습니다. 1.2.0 소스는 [`v1.2.0` 태그](https://github.com/stickleetoto/BIO-CE-Public/tree/v1.2.0)에서 확인하세요.

[구조](README.md#architecture) · [개발 환경과 빌드](README.md#developer-setup) · [MCP 연동](https://github.com/stickleetoto/BIO-CE-Public/blob/v1.2.0/docs/mcp-integration.md) ·
[기억의 시점과 변경 이력](docs/temporal-model.md) · [테스트 실행](README.md#tests-and-benchmarks) ·
[CPU 벤치마크 방법](docs/benchmark-methodology.md) · [저장소 작업 규칙](AGENTS.md) · [기여 방법](CONTRIBUTING.md)

## 라이선스

소스 코드는 [Apache-2.0](LICENSE)을 따릅니다. 이 라이선스는 BIO CE 이름과 로고의 사용 권한을 부여하지 않습니다.
기여한 코드에도 같은 라이선스가 적용됩니다.

[저작권 고지](NOTICE) · [외부 구성 요소](THIRD_PARTY_NOTICES.md) · [외부 라이선스 목록](docs/THIRD_PARTY_LICENSES.md) ·
[소스 출처 검토](docs/audit/source-provenance.md)
