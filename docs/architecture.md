# 개발 구조와 호환성 계약

chef의 기능 구현은 `plugins/chef/chef/` Python 패키지에서 관리한다.
스킬 문서는 실행 절차를 설명하고, 기존 스킬 스크립트와 훅 파일은 패키지를 호출하는 진입점이다.
Claude·Codex·Grok·Hermes의 등록 형식과 도구 차이는 런타임 경계에 둔다.

## 디렉터리의 책임

| 위치 | 책임 |
| --- | --- |
| `plugins/chef/chef/mission/` | 미션 상태, 단위 작업, 실행 관리와 통계 |
| `plugins/chef/chef/questions/` | 질문 정본, 문서 렌더링과 답 이력 |
| `plugins/chef/chef/verification/` | 검증 계획·정책, 실행, 증거, 입력 lease, 결과 재사용과 리뷰 |
| `plugins/chef/chef/slots/` | 슬롯 설정, 작업 흐름과 실행 |
| `plugins/chef/chef/dashboard/` | 읽기 전용 조회, 화면과 HTTP 응답 |
| `plugins/chef/chef/infrastructure/` | 설정 검색, 파일 저장, 경로, 잠금과 버전 관리 |
| `plugins/chef/chef/guards/` | 어댑터 계약, 셸 명령 분석과 미션 쓰기 정책 |
| `plugins/chef/chef/runtimes/` | 런타임별 로그와 도구 연결 |
| `plugins/chef/chef/workers/` | Claude·Codex·Grok 공통 역할 라우팅, 작업 기록과 runtime backend |
| `plugins/chef/chef/cli/` | 명령과 훅의 입력을 공통 구현에 연결 |
| `plugins/chef/shared/` | 공통 스킬 절차 |
| `plugins/chef/skills/`, `hooks/`, `codex/`, `grok/` | 런타임 등록, 역할, 참조 문서와 호환 진입점 |
| `plugins/chef/hermes/` | Hermes native 플러그인 등록과 스킬 진입점 |
| `plugins/chef/chef/runtimes/hermes/` | Hermes 기본 native 역할 워커, 가드와 선택 가능한 Codex·Claude·JSONL bridge backend |
| `tests/` | 개발용 회귀·통합·계약 검사와 가상 데이터 |
| `tools/` | 저장소 개발·구조 검사 |

## 설정 HealthCheck

`chef/roles/`는 native 등록·워커·진단의 역할과 경로를 해석한다. `roles`, `workers.roleDefinitions`,
`slots.codexAgentConfigs`의 기존 선언을 공유하며 같은 역할의 경로가 서로 다르면 충돌로 처리한다.
`chef/health/`는 설정 검사·실행용 역할 파일 생성·선택 확장·지문 캐시·묶음 복구를 담당한다. 선택 확장은
프로젝트별 입력과 추가 검사만 제공하며 슬롯 admission, 공용 registry 저장, 원자 복구와 프로세스 실행은 Chef가 관리한다.

`python <plugin-root>/chef_cli.py health --runtime codex --project <workspace>`의 모든 provider inspect와
`--repair` 모두 실행 보호용 gate와 marker 메타데이터를 만들 수 있다. inspect는 config, 생성물, 승인,
ACTIVE, health cache를 바꾸지 않는다. `--repair`만 선언된 생성물을 복구한다. 슬롯은 `slots health <names...> --repair` 또는
`slots health --all --repair`로 같은 엔진을 사용한다. 미션 진입·재개·워커 준비에서도 자동 실행한다.
프로젝트 확장이나 슬롯 설정은 필수가 아니다. doctor는 같은 역할 해석으로 정적 설정을 점검한다.
로그인·실행 중 host·실제 파견 성공은 별도 검증 대상이다.

모델·effort는 전역 `~/.chef/config.json`의 한 스냅샷에서 가져온다. 원본 역할 본문을 보존한 실행용 파일은
전역 health 캐시에 내용별 이름으로 저장한다. 기존 작업의 파일은 유지한다. 디스크 파일 생성은 실행 중 host의
재로드 증거가 아니며, 관측되지 않은 native 설정은 외부 워커 경로를 사용한다.

어댑터 확장은 공통 descriptor `{entrypoint, arguments, python?}`로 등록할 수 있다. 진입 파일과 명시한 Python 실행 파일은
절대 경로이고 인자는 shell 문자열이 아닌 literal argv다. 등록에는 버전별 Chef host 경로를 저장하지 않는다. 실행 시 현재
공식 Chef 설치가 descriptor를 격리된 extension host argv로 해석한다. 이 공통 API는 health provider, 슬롯 `beforeRun`,
worker `readOnlyQueries`, 기존 `beforeMission` 실행 경로에서 사용한다. 레거시 `command`/`run` 선언은 유지하며 descriptor와
동시에 쓰지 않는다.

`health.providers`는 provider `id`, 제한 시간과 고정 실행 선언을 제공한다. Chef는 extension host를 통해 provider를 부르고,
입력 범위·상태·watch 결과를 검사한다. provider는 입력·출력·실행에 필요한 절대 경로를 `watch`로 돌려야 하며, 변경 감지와
결과 재사용은 Chef가 맡는다. 역할 파일이 바뀐 복구는 `rolesChanged: true`를 알리고 해당 세션의 재로드 필요 상태를 별도로
보존한다.

조정 namespace는 `~/.chef/config.json`과 같은 user root 아래의 물리 프로젝트별 identity로 정한다. `worker.py --home`은
registry 위치만 바꾸며 이 namespace를 바꾸지 않는다. 수정은 canonical 슬롯 잠금을 잡은 다음 해당 프로젝트의 admission lease 안에서
실행하고, worker registry 잠금은 짧은 예약·상태 저장 때만 잡는다. 다른 프로젝트의 점검은 이 lease를 공유하지 않는다. 같은 프로젝트의 현재 소유권에
속한 워커가 있으면 생성물 변경을 보류한다. 과거 워커 기록은 ACTIVE 소유권으로 fence됐는지 확인하고 기록 자체를
바꾸지 않는다. 생성물 transaction은 슬롯 소유 파일만 되돌리며 공유 registry는 Chef의 짧은 entry-level compare-and-swap
API로 갱신한다. 입력이 쓰기 전후 바뀌면 보존하고 다시 계획한다.
확인할 수 없는 worker/process cleanup은 durable fence와 종료 증거가 없으면 예약·marker를 지우지 않고 보존한다.
사용자 JSON override는 선언한 편집 가능 필드에 한해 보존하며 같은 필드의 원본 변경이나 미확인 편집은 충돌이다.
ACTIVE·승인·작업 소유권을 HealthCheck가 이전하지 않는다.

HealthCheck는 설정이 원본과 일치하는지만 보지 않는다. 최종 어댑터 요구사항, 필수 검증 등급과 워커 capability를
각 활성 계층을 합성한 뒤 검사한다. 프로젝트는 `requirements`와 작업 종류별 `taskContracts`로 필수 기능, 역할,
참조와 경로 범위를 선언하고, Chef가 단위의 신뢰된 파일 범위에 맞춰 선택·검증한다.

## 의존성

- 일반 구현에서는 다른 스킬의 `scripts/`나 런타임 등록 디렉터리를 import하지 않는다.
- 패키지 안에서는 `chef`로 시작하는 명시적 import를 쓴다. `sys.path` 조작은 직접 실행되는 호환 진입점의 부트스트랩에만 둔다.
- 잠금·저장·경로 기능은 슬롯 CLI 같은 상위 기능에 의존하지 않는다.
- 런타임별 로그 해석과 프로세스 연결은 `runtimes/`에 둔다. 공통 기능은 이 명시적 경계를 통해 사용한다.
- 대시보드는 조회와 화면 표시만 담당한다. 승인·작업 실행·상태 변경 기능을 화면에 추가하지 않는다.
- 파일은 변경 이유가 같은 기능끼리 묶는다. 줄 수를 맞추기 위한 분할이나 모든 기능을 모으는 `utils.py`는 피한다.
- 호환 진입점은 `tools/entrypoints.json`과 `tools/generate_entrypoints.py`에서 생성한다. 등록 파일마다 기능을 따로 구현하지 않는다.

## Claude·Codex·Grok 공통 워커

세 런타임의 미션 코디네이터는 `plugins/chef/worker.py`와 `chef.workers` 공통 구현을 통해 각 역할을 라우팅한다. 이 CLI는 Python 3.11 이상에서 Windows·macOS·Linux를 지원한다. 저장소는 기본 `~/.chef/workers` 또는 `CHEF_WORKERS_HOME` 아래 로컬 JSON registry와 파일 잠금으로 작업·라우팅 이력·품질 집계를 보관한다. `worker.py --home <path>`는 사용자별 별도 registry를 지정한다.

`chef.workers.policy`는 사용자 전역 `~/.chef/config.json`과 프로젝트·요청 설정에서 `mode`, 허용 서비스 `runtimes`, 역할별 서비스 고정 `roleRouting`을 해석한다. 충돌과 형식 오류는 인증 전에 거부하며 선택된 정책·최종 허용 목록을 작업 요청에 저장한다. 후보 조회와 rate-limit 대체는 이 저장된 범위를 사용한다. 전역 설정 변경은 새 파견부터 적용하고 진행 중 작업의 범위를 바꾸지 않는다.

`chef.workers.role_settings`는 `~/.chef/config.json` 한 파일만 모델·effort의 실행 권위로 사용한다. 최초 생성과 구형 파일 보완은 부모 실행 경로와 doctor가 `templates/user-config.json`으로 수행하며 worker CLI는 전역 config를 자동 초기화하지 않는다. 초기화는 공유 잠금과 원자적 저장을 사용하고 기존 값·계정·라우팅은 보존한다. 형식 오류·미지원 configVersion은 덮어쓰지 않고 실패한다. 프로젝트 역할 헤더는 지침과 native 제약 확인에만 사용한다. 선택한 모델·effort를 요청에 고정해 supervisor와 대체 후보가 재사용한다. `config show`는 공통 파일과 native 차이를 보여 주며 Codex sync-native는 기존 등록 헤더만 전역 파일에 맞춘다.

`chef.workers.profiles`는 개인 설정의 다중 계정을 등록하고 접수 시 로그인 공간과 우선순위를 고정한다.
`chef.runtimes.accounts`는 각 CLI의 로그인 공간 환경변수와 관찰 계정 ID 해시를 담당한다. 후보는
`(runtime, profile)`로 식별하며 역할·도구·허용 범위를 충족한 최상위 계층에서 런타임과 계정을 차례로 고른다.
계정 수로 런타임 선택에 가중치를 더하지 않는다. 한도·재시도는 계정별이고 후속 세션은 원래 계정에 고정한다.
자식 환경만 변경하며, 런타임이 같아도 다른 로그인 공간은 native 호스트에 넘기지 않는다.
등록이 없으면 기존 단일 계정 계약을 유지한다. 등록·제한·대체 조건은 [공통 워커 계약](../plugins/chef/skills/mission/references/cross-runtime-workers.md#여러-계정과-우선순위)에 있다.

후보는 현재 사용 가능한 런타임 CLI·로그인, 역할 정의와 도구 역량을 충족해야 한다. 수정 후속 작업은 요청의 `previous` job key를 통해 이전 역할과 같은 런타임·세션을 이어가며, 독립 검토는 새 맥락을 선택한다. 동일 역할·조건의 독립 검증 품질 기록이 후보마다 최소 5건 있고 성공률 차이가 20%p 이상이거나 재작업률 차이가 0.5회/건 이상일 때만 품질 차이를 선택에 반영한다. 그 밖에는 진행 중 작업이 적은 후보를 고르고 동률은 순환한다. 활성 작업 수는 admission cap이 아니며 별도 동시 실행 상한을 두지 않는다.

품질 기록은 워커의 자기 보고로 만들지 않는다. `complete_unit`이 기존 검증 receipt·최신성·독립 리뷰 조건을 통과할 때만 고려한다. 출력 파일 해시가 검증 snapshot과 일치하고 결과가 성공·완료 상태이며 실제 관찰 모델·effort가 선택 경로와 일치해야 한다. 실제 실행 정보가 없거나 검증이 부족하면 품질 표본으로 세지 않는다.

외부 워커의 인증이 작업 전에 실패하거나 실제 시작에서 세션·작업 흔적 없이 명확한 한도 초과만 반환한 경우, 파일 snapshot이 그대로이고 프로세스가 정리됐을 때 다음 후보로 자동 전환한다. 한 파견 안에서 각 후보를 한 번 시도하고 미완료 후속 요청에는 공유 로컬 상태의 60~900초 backoff를 적용한다. 이 간격은 서비스 reset 시각·잔여 quota를 추정하지 않는다. 세션 시작이나 등록된 검증·작업 준비 뒤에는 자동 재전달하지 않는다. 전환 결과가 current native host면 `wait`가 native handoff를 반환한다.

`dispatch`는 등록 프로젝트 root, 초기화된 미션·단위 계약과 현재 ACTIVE 소유권에 요청을 결부한다. native 선택은 현재 세션의 역할 도구를 사용하며, 외부 선택은 분리 supervisor가 각 런타임 CLI를 실행한다. 결과는 근거 파일·입력 snapshot과 함께 기록되며 미션 단위의 승인·완료 상태를 직접 바꾸지 않는다. `status`, `wait`, 취소, 소유권 복구와 미완료 실행 정리는 토큰으로 fence된 특정 작업에 한정된다. 설치·요청 JSON·대기·복구 절차는 [공통 워커 계약](cross-runtime-workers.md)에 있다.

실제 런타임의 SessionStart가 현재 워커 예약과 연결돼야 결과를 받는다. 이를 확인하려고 별도 모델 호출이나 셸 차단 명령을 실행하지 않는다. Codex 구조화 쓰기 워커는 시작 전에 실제 workspace에서 현재 Chef의 SessionStart와 PreToolUse가 각각 신뢰된 훅으로 로드되는지 조회한다. 구조화 편집은 Claude·Codex의 범위 검사 또는 Grok의 JSON 변경안 적용으로 처리한다. Grok 적용기는 지정 경로와 사전 SHA-256, 쓰기 권한을 적용 직전까지 재검사한다.

일반 역할의 셸 명령은 호스트 권한에 맡기며 프로젝트 명령 가드에는 넘기지 않는다. 공통 훅은 경로를 식별할 수 있는 미션 검증 기록 쓰기를 거부한다. Claude 관리 워커의 셸 도구에는 기존 native 허용·질문·거부 규칙을 적용한다. Grok의 일반 역할에도 셸 도구를 노출하지만 호스트 권한을 대신 부여하지 않는다. 읽기 전용 역할의 조회 범위와 등록 검증의 감독자 실행 계약은 유지한다. Windows Job Object 또는 POSIX 프로세스 그룹은 자식 프로세스 수명을 관리한다. [검증 기록의 OS 권한](../plugins/chef/skills/mission/references/verification-workflow.md#검증-기록의-쓰기-권한)은 작업 계정 또는 호스트 샌드박스의 분리를 사용한다. 결과를 통합하기 전에 diff와 증거를 확인하고, `needs-inspection`은 프로세스 종료와 부분 변경 정리·증거 기록을 확인한 뒤에만 새 시도를 허용한다.

## Hermes 전용 워커

Hermes 연결은 macOS·Linux의 로컬 terminal backend를 대상으로 하며 native 세션·작업 식별자를 사용한다.
모델이 도구 인자로 넘긴 세션이나 작업 폴더를 신뢰한 실행 문맥으로 사용하지 않는다. 현재 작업의 슬롯 연결을
사용하고 프로세스 전역 `cwd`나 세션 환경변수를 변경하지 않는다. 준비와 미션 진입은 별개이며 슬롯 선택만으로 ACTIVE를 만들지 않는다.

Hermes 코디네이터는 기본적으로 현재 Hermes 프로필의 모델과 인증으로 여섯 Chef 역할을 파견한다. 선택 설정은
`workers.hermesRoles`에서 역할별 `model`과 `provider`를 지정한다. Codex와 Claude는 별도 내장 backend이며,
Codex는 등록된 역할 TOML과 `workers.codexArguments`를 사용하고 Claude는 `workers.claudeRoles`로 역할별 설정을 받는다. 명시된 backend만 선택하고 다른 인증이나
모델로 자동 대체하지 않는다. 워커 도구는 동일한 native 작업 권한을 거치며 세션·작업 소유권을 확인할 수 없으면 실행을 막는다.
Hermes native 워커는 역할별 effort를 지정하지 않고 호스트의 reasoning 설정을 따른다.
연결된 Codex TOML의 지침과 모델을 읽되 `model_reasoning_effort`는 Hermes 실행 설정으로 가져오지 않는다.

외부 워커는 명명된 `workers.attachments` 항목으로 실행한다. 각 항목은 절대 경로 실행 파일과 인자 배열만 받으며,
bridge는 제한된 JSONL 프로토콜로 역할과 도구를 요청한다. 모든 도구 호출은 현재 native 작업의 같은 가드와 권한을 통과한다.
bridge 실행 파일과 그 자식은 관리자가 신뢰해야 한다. 이 연결은 OS 파일시스템 sandbox가 아니다. Claude CLI 연결은
별도의 내장 backend가 제공한다. 공통 Claude·Codex·Grok 워커 라우터와 Hermes native의 worker 설정·실행 경로는 별개이며 서로의 설정을 상속하지 않는다. Hermes 경로는 Grok ACP를 실행하지 않는다.
작업 대기열의 새 Hermes 세션 생성, Hermes SQLite 대화 기록의 암묵적 변환, 서비스별 인증·채널 설정은 이 연결의 책임이 아니다.

## 유지하는 외부 계약

통합 CLI는 설치 번들의 `chef_cli.py`가 기존 실행 서비스로 전달한다. 보호된 미션 전환은 같은 번들의 절대 경로와
호스트 훅의 영수증 검사를 거친다. 기존 스크립트와 Hermes native 도구를 통해 같은 작업을 이어갈 수 있다.
새 문서 생성과 공유 검사, 워커 표준 입력과 정형 지적 기록은 [CLI 계약](../plugins/chef/skills/mission/references/cli.md)에 둔다.

대시보드의 문서 열람은 개요의 미션·활동 수집과 분리한다. 서버 시작 때 준비한 작업 공간·미션 저장 위치를
재사용하고, 어댑터·레지스트리·로컬 설정·등록 대상 경로가 바뀌면 다시 준비한다. 문서 요청은 소속 미션을
경로에서 구하며, 전체 미션을 열거하지 않는다. 실제 경로의 포함 관계와 해당 문서의 공유 여부·해시는 매번
검사한다. 접근 설정을 다시 확인하지 못하면 이전 허용 목록으로 파일을 제공하지 않는다.

기존 스킬·훅·자동화가 호출하는 스크립트 경로, 명령 인자와 종료 코드, 훅 JSON 입출력을 유지한다.
직접 실행되는 CLI의 stdout·stderr는 운영체제 코드페이지와 무관하게 UTF-8을 사용한다.
어댑터 검색·덮어쓰기 순서, 상태 파일 이름과 형식, 승인과 세션 소유권 조건도 유지한다.
개인 어댑터나 실행 중인 미션을 구조 변경 때문에 마이그레이션하지 않는다.

파일 저장 구현을 합칠 때는 인코딩, 줄바꿈, 원자적 교체, 임시 파일 정리와 동기화 보장을 구분한다.
기존 text writer는 프로세스 umask가 적용되는 생성 모드를 유지하고, mkstemp 기반 writer는 제한된 생성 모드를 유지한다.
잠금은 기존 영구 gate와 PID marker 계약을 유지한다. 살아 있는 소유자의 잠금을 시간만으로 회수하지 않는다.
gate는 빈 파일에서도 잠글 수 있다. 잠그기 전에 초기 바이트를 쓰면 다른 Windows 소유자의 잠금과 충돌하므로 쓰지 않는다.

검증 결과 재사용에는 분리된 구현 파일도 식별해야 한다. 구현이 바뀌면 과거 결과를 새 실행의 증거로 재사용하지 않는다.
기존 결과는 이력으로 읽을 수 있으며, 코드 변경에 따른 보수적인 재검증은 정상 동작이다.
새 구현 지문은 설치 절대 경로와 무관하게 패키지의 모든 Python 파일 이름과 내용으로 계산한다.
상태·결과 JSON의 스키마는 유지한다.
Windows의 일시적인 읽기 공유 충돌(오류 5·32·33)은 같은 완성된 임시 파일로 최대 0.5초 동안 교체를 재시도한다.
호출자가 잡은 gate를 유지하며, 충돌이 계속되면 기존 목적지 파일을 삭제하지 않고 실패한다.

## 운영체제 경계

실제 파일 경로는 실행 OS의 규칙으로 해석한다. POSIX 파일명의 리터럴 역슬래시는 경로 구분자로
바꾸지 않는다. 존재하는 경로의 동일성은 파일시스템의 실제 식별자로 비교하고, 포함 관계도 실제
부모 디렉터리를 확인한다. Linux 경로 전체를 소문자화하지 않으며, 슬롯 자체의 링크 거부와
동일한 작업 공간의 별칭 판정은 별개로 유지한다.

검증 프로세스의 argv는 실행 파일과 인자 배열로 검사한다. 일반 인자의 셸 기호는 데이터이며,
명시적으로 셸을 호출할 때만 명령 문자열을 셸 문법으로 분석한다. 검증 가드는 `guard.argv(argv, cwd)`를
제공하고 기존 문자열 콜백도 호환한다. 실행 시 실제 cwd와 환경변수 PWD를 일치시킨다.
이 계약은 Claude·Codex·Grok·Hermes가 사용하는 공유 검증 경로에 적용한다.

검증 실행과 지원되는 리뷰 명령은 계획 입력 경로의 cooperative lease를 등록하고, 공유 쓰기 가드는 지원되는 파일 도구·알려진
리터럴 쓰기 대상과 Rename 경로의 사용 직전에 충돌을 검사한다. 경로 별칭 목록은 lease 등록 때 계산한다. lease 저장소와 경로
인덱스는 중첩 깊이·크기에 제한이 있으며 상태를 안전하게 확인할 수 없거나 한도를 넘으면 fail closed한다. 이는 OS 파일 잠금이나
임의 프로세스 쓰기 차단이 아니므로, 해석할 수 없는 동적 shell 경로·미계측 쓰기·분리된 후손 프로세스는 보장하지 않으며 미계측
변경은 실행 뒤 입력 hash로 감지한다. 같은 단위의 검증·계약 변경·완료 처리는 단위 실행 gate로 직렬화한다.

슬롯 런처는 런타임 CLI 인자와 터미널 백엔드를 분리한다. GUI가 없는 Hermes는 현재 작업의
`chef_slot`을 사용한다. 다른 런타임의 터미널 실행은 사용 가능한 백엔드를 먼저 확인한다.
Python 실행 환경은 자식 프로세스에만 연결하며 시스템 Python 별칭이나 부모 PATH를 바꾸지 않는다.
POSIX의 개인 캐시 실행기는 원래 인터프리터 경로를 exec하여 가상환경을 유지한다.

0.6부터 OS별 어댑터 설정층과 `runtimes.claude`를 지원한다. 기존에 무시되던 Claude 설정층을
개인 어댑터에 작성했다면 이제 적용되므로 업데이트 전에 확인한다. 정확한 병합 순서는
[어댑터 계약](../plugins/chef/skills/mission/references/adapter-schema.md)을 따른다.

## 변경과 검증 순서

1. 변경 전 전체 회귀 검사를 실행해 기준 결과를 확보한다.
2. 테스트를 배포 트리 밖으로 옮기고, 공통 패키지와 기존 경로의 진입점을 연결한다.
3. 기반 기능을 추출한 뒤 슬롯·미션·검증·대시보드를 책임별로 분리한다.
4. 테스트의 동작·입력·검증 조건을 보존하며 새 소유 모듈로 import와 패치 위치를 갱신한다.
5. 구조 검사, 전체 회귀 검사, 임의 작업 폴더와 복사된 설치 트리에서의 명령·훅 검사를 수행한다.
6. Windows/macOS/Linux와 Python 3.11·3.13의 CI 결과를 확인한다. 로컬 결과와 미실행 환경을 구분한다.
7. 공개 경계 점검과 저장소 완료 절차에 따라 배포·설치본·실행 중 대시보드를 확인한다.

테스트는 정답이 아닌 현재 구현을 복제하지 않는다. 실패하는 단언을 지워서 빨간 스위트를
녹색으로 만들지 않는다. 같은 계약을 남은 시나리오나 코퍼스가 여전히 잡으면 그 밖의 테스트는
지울 수 있다. 위험한 동작인 상태 변경·동시 실행·경로 접근·검증 재사용을 실제 관찰 결과로 확인한다.
구조 검사는 테스트 혼입, 구현의 경로 조작과 등록 디렉터리 의존이 다시 생기면 실패해야 한다.

Hermes의 미션 상태 변경은 `chef_mission` 도구 handler가 담당한다. 사전 훅은 검증만 하며 shell marker는 native bridge에서 거부한다. `contracts.py`는 명시된 외부 읽기 파일과 역할 지침·모델 정책의 해시를 확인한다. Claude·Codex·Grok의 기존 echo marker는 아래 실행 경계에 따라 전용 명령으로 전환한다. 기존 상태 CLI·훅 경로는 유지한다.

## 미션 전환의 실행 경계

Claude·Codex·Grok은 `mission_control.py`로 open·resume·close를 실행한다. 실행 전 훅은
실제 런타임·세션·cwd와 호출 인자를 대조하고 2분 유효한 요청별 1회용 영수증만 기록한다.
ACTIVE·일회 허용·세션 기록의 변경은 호스트가 명령 실행을 허용한 뒤 CLI에서 수행한다.
CLI는 ACTIVE 잠금 안에서 준비 당시 소유권·어댑터·경로와 현재 정책을 재검사한다.
resume은 세션과 런타임을 함께 교체하며 최초 열린 시각을 유지한다. 영수증은 OS 보안 경계가 아니다.
기존 echo 마커는 변경 없이 새 명령을 안내하며, Hermes는 native 도구 handler에서 상태를 확정한다.


## 파견과 확장

native 역할은 호스트의 기존 도구로 직접 호출한다. 자동 서비스·계정 선택은 `chef dispatch <단위> --role <역할>`이 담당한다. 호스트 훅이 호출자와 단위를 검사해 내부 문맥을 만들고 실행 CLI가 소유권·설정·유효기간을 다시 확인한다. 코디네이터가 요청·결과 파일이나 식별자를 작성하지 않는다. 같은 호출은 기존 작업을 수집하며 `--retry`만 명시적 새 시도다.

프로젝트 확장은 선택된 Chef의 `chef.workers.dispatch.API_VERSION == 1`과 `check(payload, command, tool)`을 사용할 수 있다. 이 읽기 전용 API는 현재 번들의 짧은 명령과 실제 호출자·단위를 검증해 worker request를 반환하며, 파견 명령이 아니면 None을 반환한다. 요청 기록·접수·실행은 하지 않는다. 확장은 반환된 역할·파일 범위에 프로젝트 제약을 추가하며 공통 명령 파서를 다시 구현하거나 일반 CLI 전체를 허용하지 않는다. Chef는 확장이 없어도 같은 명령으로 동작한다.
