# Claude·Codex·Grok 역할 파견

현재 호스트의 native Agent·서브에이전트 도구를 직접 호출하거나 `chef dispatch <단위> --role <역할>`을 쓴다. native 호출에는 Chef 선접수나 결과 후등록이 없다. 파견·결과용 JSON과 세션·요청 ID·도구 목록·job key·token은 코디네이터가 조립하지 않는다.

`dispatch`는 저장된 단위 브리프와 실제 호스트 훅 문맥으로 요청을 구성한다. 자동 서비스·계정·모델 선택, 외부 CLI 감독 실행과 결과 수집을 처리한다. 같은 명령을 다시 호출해 기존 결과를 수집하며, 역할·지시를 바꾼 새 시도는 종료된 작업에 `--retry`를 붙인다. 독립 리뷰는 새 맥락과 최신 검증에 묶이고 결과 기록도 자동 처리한다. 현재 호스트 전용 역할·MCP가 필요하면 native 도구를 사용한다. 같은 작업을 두 경로에 중복 파견하지 않는다.

작업 전 인증·rate limit 실패는 변경과 남은 자식 프로세스가 없을 때만 기존 정책으로 다른 허용 계정·서비스를 선택한다. 실행 중 실패·부분 변경·needs-inspection은 자동 재실행하지 않는다. 실제 서비스 한도·잔여 크레딧·과금은 추측하지 않는다. Windows·macOS·Linux에서 같은 CLI를 사용한다.

## 자동 배정 켜기·끄기

| 모드 | 파견할 서비스 |
| --- | --- |
| `auto` (기본) | Claude·Codex·Grok 중 자동 선택 |
| `native` | 파견 요청을 만든 현재 서비스만 사용. Claude 세션이면 Claude만 사용 |
| `claude` / `codex` / `grok` | 지정한 서비스만 사용. 현재 세션과 다르면 해당 CLI로 실행 |

`dispatch --mode native`는 현재 서비스의 CLI로 후보를 제한한다. 현재 호스트의 native 도구를 쓰려면 그 도구를 직접 호출한다. `dispatch`가 호스트 도구를 실행하는 척하거나 수동 handoff를 요구하지 않는다.

사용자가 “이번 미션은 Claude만”, “자동 배정 꺼”, “다시 자동 배정 켜”라고 하면 코디네이터는 각각 `claude`, `native`, `auto`로 해석하고 적용 모드를 짧게 알린다. 해당 미션의 이후 **모든 역할 요청**에 `mode`를 전달하며 수정·검증·리뷰에도 유지한다. 이어받을 때에는 미션 기록과 대화에 남긴 사용자 선택을 먼저 확인한다. 모델 이름을 물을 필요는 없다. 현재 서비스만 쓰는 모드에서도 구현과 독립 리뷰의 맥락 분리는 유지한다. 이 옵션은 미션 역할 파견에 적용하며 현재 코디네이터 자체의 서비스를 바꾸지는 않는다. 미션 없는 직접 작업은 기존 절차를 따른다.

모든 프로젝트에 쓸 전역 기본값은 `~/.chef/config.json`에 설정한다. `~`는 Windows·macOS·Linux 각각 현재 사용자의 홈 디렉터리다. 예를 들어 자동 배정을 끄고 현재 서비스만 쓰려면 아래처럼 둔다. `auto`로 바꾸면 다시 켜며, `claude`·`codex`·`grok`으로 특정 서비스를 고정할 수도 있다. 파일이 없으면 기본값은 `auto`이고 조회만으로 파일을 만들지 않는다. 잘못된 JSON·형식·모드는 사용 전에 오류로 알리며 자동 배정으로 조용히 되돌리지 않는다. 다른 전역 설정 키는 보존한다.

```json
{"workers": {"mode": "native"}}
```

프로젝트에서만 다르게 쓸 기본값은 어댑터 또는 개인 `local.json`의 같은 `workers.mode`에 설정한다. 기존 `workers`의 다른 항목은 보존한다. 이 필드는 Claude·Codex·Grok 공통 dispatcher에 적용하며 Hermes의 기존 backend 선택에는 적용하지 않는다.

실행별로는 `dispatch --mode native`를 쓰거나 요청 JSON에 `"mode": "native"`를 넣는다. CLI 옵션 > 요청 `mode` > `CHEF_WORKERS_MODE` 환경변수 > 어댑터 `workers.mode` > 전역 `~/.chef/config.json`의 `workers.mode` > `auto` 순으로 적용한다. 허용 서비스·역할 규칙을 함께 적용하므로 전역 파일은 모드 override가 있어도 매 파견 전에 읽고 검증한다. 잘못된 전역 JSON을 무시해 제외 서비스를 다시 허용하지 않는다. 환경변수를 쓰면 같은 환경에서 시작한 Chef 세션의 기본값이 된다.

```powershell
$env:CHEF_WORKERS_MODE = "native"
```

```sh
export CHEF_WORKERS_MODE=native
```

`auto`로 바꾸면 자동 배정을 다시 켠다. 환경변수 설정은 서비스 CLI를 시작하기 전에 한다. 단일 서비스 모드에서는 다른 서비스의 인증·역할 검사도 하지 않고, quota·도구 부족·인증 실패 때 다른 서비스로 넘어가지 않는다. 허용 서비스 안에서 실행할 수 없으면 이유를 보고한다. 응답의 `mode`와 `allowedRuntimes`로 적용 모드와 해당 역할의 최종 후보 범위를 확인한다.

모드는 작업 접수 시 저장되며 이미 접수한 작업을 취소하거나 재파견하지 않는다. 전역 파일 변경은 다음 파견부터 반영하며 기존 작업은 접수 당시 모드를 유지한다. 모드 변경 뒤 새 작업은 새 `requestId`를 사용한다. 실행 중 어댑터를 수정하면 기존 설정 동일성 검사로 워커가 멈출 수 있으므로, 진행 중 전환에는 전역 파일 또는 이후 요청의 `mode`·`--mode`를 사용한다. 미션별 자연어 선택은 코디네이터가 이후 요청에 전달하는 선택이며 별도 미션 상태 필드를 자동 수정하지 않는다.

## 허용 서비스와 역할별 고정

일부 서비스만 자동 배정에 쓰려면 `workers.runtimes`를 지정한다. 생략하면 세 서비스를 모두 허용한다. 비어 있는 목록·중복·지원하지 않는 서비스 이름은 오류다. 제외한 서비스는 역할·인증 확인과 rate-limit 대체 후보에서도 제외한다. 동시 실행 수를 제한하는 옵션은 아니다.

역할별 고정은 `workers.roleRouting`에 정규 역할 이름과 `runtime`을 적는다. 예를 들어 아래 전역 설정은 Claude·Codex 안에서 조사·구현·검증을 자동 배정하고 첫 리뷰·재리뷰는 Claude로 고정한다.

```json
{
  "workers": {
    "mode": "auto",
    "runtimes": ["claude", "codex"],
    "roleRouting": {
      "code-reviewer": {"runtime": "claude"},
      "reviewer-small": {"runtime": "claude"}
    }
  }
}
```

역할 키는 `researcher`, `dev-small`, `dev-medium`, `verifier`, `code-reviewer`, `reviewer-small`이다. 사용자 정의 native 역할 이름이 있어도 이 논리적 역할 키로 지정한다. 요청의 `review`·`audit`은 `code-reviewer`, `reviewSmall`은 `reviewer-small` 규칙을 사용한다. 고정할 서비스는 `claude`·`codex`·`grok`이며, `runtime: "auto"`는 상속한 해당 역할의 고정을 풀고 허용 서비스 안의 자동 선택으로 돌린다. 역할별 모델·effort는 아래 공통 config 계약을 따른다.

`runtimes`는 요청 > 프로젝트 어댑터 > 전역 설정 순으로 선택하며 상위 목록이 하위 목록 전체를 대체한다. `roleRouting`은 전역 → 프로젝트 → 요청 순으로 **역할별 항목을 덮어쓴다**. 지정하지 않은 역할의 전역 규칙은 유지한다. 요청에서 직접 지정할 때에는 `runtimes`와 `roleRouting`을 요청 최상위에 쓴다. 명시적 사용자 선택이 없으면 코디네이터가 전체 목록이나 빈 규칙을 임의로 주입하지 않는다.

실행 범위는 허용 서비스와 모드, 역할별 고정의 교집합이다. 전체 설정의 역할 고정이 허용 목록 밖의 서비스를 가리키거나, `native`·단일 서비스 모드와 다른 서비스를 고정하면 어떤 역할도 파견하기 전에 설정 오류로 알린다. 예를 들어 Codex 세션에서 `native`와 Claude 리뷰 고정을 함께 쓰려면, 먼저 리뷰 규칙을 `runtime: "auto"`로 풀거나 모드를 `auto`로 바꿔야 한다. 상위 모드 옵션만으로 제외 서비스나 역할 고정을 조용히 무시하지 않는다.

고정 리뷰가 quota·도구·인증 문제로 실행되지 않으면 다른 서비스에 넘기지 않고 실패 이유를 보고한다. 주기적인 모델 재호출로 기다리지 않는다. 독립 리뷰는 같은 서비스에서도 새 맥락을 유지한다. 선택된 정책과 최종 허용 목록은 접수 시 작업에 저장하며, 설정 변경이나 rate-limit 대체로 진행 중 작업의 범위를 넓히지 않는다. 후속 작업의 `previous` 런타임도 새 정책에서 허용될 때만 재개 후보가 된다.

## 여러 계정과 우선순위

Claude·Codex·Grok 모두 런타임 하나에 여러 계정 프로필을 등록할 수 있다. 등록은 개인 `~/.chef/config.json`의
`workers.profiles`에서만 한다. 프로젝트·요청에는 로그인 경로를 등록하지 않고 안정적인 프로필 ID를 참조한다.
아래는 가상의 계정 이름과 경로를 사용하는 예다. 인증정보는 CLI에서 각 로그인 공간에 직접 설정한다.

```json
{
  "workers": {
    "profiles": {
      "claude-primary": {"runtime": "claude", "priority": 10},
      "claude-spare": {"runtime": "claude", "profileDir": "~/.config/chef-accounts/claude-spare", "priority": 100},
      "codex-primary": {"runtime": "codex", "priority": 10},
      "codex-spare": {"runtime": "codex", "profileDir": "~/.config/chef-accounts/codex-spare", "priority": 100},
      "grok-primary": {"runtime": "grok", "priority": 10},
      "grok-spare": {"runtime": "grok", "profileDir": "~/.config/chef-accounts/grok-spare", "priority": 100}
    }
  }
}
```

`priority`는 0~1000000 정수이며 생략하면 100이다. 작은 값부터 사용한다. 역할·도구·허용 범위와 인증을 충족하는
가장 높은 우선순위 계층을 먼저 고른 다음, 기존 품질·부하 기준으로 런타임을 고르고 같은 런타임의 계정끼리
부하와 순환 순서로 분산한다. 한 런타임에 계정을 많이 등록해도 그 런타임의 배정 비중은 늘지 않는다.
우선 계정이 바쁘다는 이유만으로 하위 계층을 쓰거나 동시 실행 상한을 추가하지 않는다.

`profileDir`는 절대 경로 또는 `~/`로 시작하는 경로이며 Chef가 홈을 확장한다. 생략하면 등록 시점의 기본 로그인
공간을 작업 접수 때 고정한다. Claude의 unset 기본 경로는 그대로 보존한다. 실행 어댑터는 각각
`CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `GROK_HOME`을 자식 프로세스에만 적용하고 상속한 인증 override는 제거한다.
로그인 확인·실제 세션 시작과 작업 실행·사용량 수집은 같은 바인딩을 사용한다. 각 프로필에도 필요한 CLI 설정·훅
신뢰를 준비해야 하며, 기존 로그인이나 설정 파일을 다른 계정 폴더에 복사하지 않는다.

프로필을 하나도 등록하지 않으면 기존 단일 계정 동작을 유지한다. 일부 런타임만 등록하면 나머지는
`codex-default` 같은 `<runtime>-default` ID로 기존 기본 계정을 유지한다. 이름 충돌은 설정 오류다.
같은 로그인 공간 또는 CLI에서 관찰한 동일 계정 ID는 중복 용량으로 세지 않는다. 계정 ID를 관찰할 수 없는
형식은 로그인 공간 기준으로 구분하며 다른 폴더의 동일 계정 여부를 추측하지 않는다. 기록에는 계정 ID의 해시만 보관한다.

계정 범위는 전역·프로젝트·요청의 `allowedProfiles`와 현재 역할의 `roleRouting.<역할>.allowedProfiles`를
교집합으로 제한한다. 각 목록은 비어 있지 않은 등록 프로필 ID 배열이다. 상위 요청으로 제외 계정을 다시
허용할 수 없다. 역할 규칙에는 `{"runtime":"claude","profile":"claude-primary"}`처럼 계정을 고정하거나
`profile: "auto"`로 우선순위를 따르게 한다. 요청 최상위 `profile`, `--profile <ID|auto>`, 반복 가능한
`--allowed-profile <ID>`도 지원한다. 계정 고정은 런타임·허용 목록과 일치해야 하며 사용할 수 없으면 실패한다.
프로필 설정 오류나 경로 형식 오류를 인증 실패로 숨겨 대체 계정을 고르지 않는다.

인증이 작업 시작 전에 실패했거나 세션 시작·작업 흔적 없는 명확한 한도 초과만 반환하면, 변경이 없고 자식이 정리된
경우에만 저장된 범위의 다음 계정으로 전환한다. 별도 모델 probe는 실행하지 않는다. 같은 런타임의 다른 계정도 후보가 된다. 한 요청에서 같은
프로필과 관찰된 계정을 반복 시도하지 않는다. 한도 backoff는 계정별이며 정상 계정을 함께 차단하지 않는다.
실행 중 실패·타임아웃·부분 변경은 자동으로 다른 계정에서 재실행하지 않는다.

일반 역할은 셸 명령을 프로젝트의 명령 목록과 대조하지 않는다. 셸 도구를 네이티브 호스트가 제공·허용하는 방식은
그대로 적용되며, Chef가 호스트 권한을 대신 승인하지 않는다. Codex 구조화 쓰기에는 실행할 workspace의 신뢰된
Chef PreToolUse와 SessionStart가 각각 확인되어야 한다. Grok JSON 변경안과 등록 검증은 감독자가 기존 경로로 처리한다.

`previous`가 있는 계정 작업은 원래 프로필·로그인 바인딩을 유지한다. 사용할 수 없거나 계정이 바뀌면
명시적인 새 독립 작업을 요구하며, 기존 세션 ID를 다른 계정에 전달하지 않는다. 독립 리뷰는 이전 세션을
재개하지 않고 새 우선순위를 따른다. 우선 계정이 회복되면 다음 새 작업부터 다시 우선한다.
접수한 작업의 프로필·우선순위·허용 범위는 전역 설정을 바꿔도 바뀌지 않는다.

짧은 `dispatch`는 선택된 계정의 CLI를 감독 실행한다. `--mode native`는 현재 호스트와 같은 서비스·로그인 공간으로 후보를 제한하며 호스트 Agent 도구를 호출한다는 뜻은 아니다. 실제 native 역할 도구는 호스트에서 직접 호출한다. 결과의 `worker.runtime`·`worker.profile`·`worker.reason`과 상세 기록으로 선택을 확인한다.
Hermes native의 기존 backend 설정은 이 공통 워커 계정 정책과 별개다.

## 파견·수집 계약

```text
chef dispatch U1 --role researcher
chef dispatch U1 --role researcher --wait 30
chef dispatch U1 --role researcher --status
chef dispatch U1 --role researcher --cancel
chef dispatch U1 --role researcher --retry
```

`chef`는 현재 번들의 `python "<plugin-root>/chef_cli.py"`다. 프로젝트 루트에서 단독 명령으로 호출한다. 호출자 세션은 ACTIVE에서 복사하지 않고 native 훅에서 전달하며 실행 시 다시 대조한다. 훅의 내부 문맥은 2분·1회 실행에 결부된다. 후속 같은 호출은 저장된 실행을 재사용하므로 명령 실패·조회가 중복 실행을 만들지 않는다. `--retry`는 완료·실패·취소가 확인된 작업의 명시적 새 시도다.

`--prompt`는 추가 작업 지시, `--file`은 승인된 구현 파일의 선택, `--input-path`는 추가 읽기 입력이다. `--mode`·`--profile`·`--stage`는 필요한 실행 선택만 전달한다. 결과에는 단위·역할·실제 서비스·상태·요약·상세 기록 위치가 나온다. 내부 key·token을 복사하거나 결과 JSON을 작성하지 않는다. 검증·리뷰·미션 단위 완료는 기존 계약으로 판단하며 워커 성공만으로 완료하지 않는다.

읽기 역할은 Read·Grep·Glob 또는 허용된 literal 조회 명령을 사용한다. 임의 Python·셸 코드·리디렉션을 읽기 조회로 간주하지 않는다. 프로젝트의 추가 가드는 계속 적용된다. 정상 파견을 위해 문법·가드 소스를 조사하거나 파일을 손으로 조립해야 한다면 파견 오류다.

`chef dispatch <단위> --role verifier`는 등록된 검증 계획을 Chef 실행기에 넘긴다. 실행기는 미션 소유자, 단위, 계획 해시를 확인하고 프로젝트 정책에 따라 검증한다. Claude·Codex·Grok에는 실제 검증 결과와 receipt가 전달되며 별도의 셸 실행을 요청하지 않는다. 모델 응답이 실행 결과를 대신하지 않는다.

기존 `worker.py dispatch --request`·`native-result`와 key·token 기반 API는 이미 접수한 작업·기존 자동화를 수집하기 위한 호환 API로 유지한다. 새 코디네이터 절차에서 이 API를 구성하지 않는다. 저장소는 `CHEF_WORKERS_HOME` 또는 `~/.chef/workers`를 사용하며 기존 기록을 삭제·재접수하지 않는다. 중단된 작업의 부분 변경·프로세스를 확인한 뒤 `chef dispatch <단위> --role <역할> --reconcile`로 현재 상태의 검사 기록과 예약 해제를 요청한다. Chef가 근거 파일을 생성하며 살아 있는 실행이 있으면 거부한다. 새 시도는 그 뒤 `--retry`로 요청한다.

## 역할별 모델과 effort

Claude·Codex·Grok의 모델·effort 실행 기준은 **`~/.chef/config.json` 한 파일**이다. 각 설치본의 설정이나 역할 헤더를 기본값으로 겹쳐 읽지 않는다. `templates/user-config.json`은 최초 생성·구형 파일의 일회 보완·doctor의 누락 복구용 템플릿이며, 이미 완성된 전역 파일을 읽을 때는 열지 않는다. native 헤더도 이 템플릿에서 생성한 등록 기준일 뿐 최종 모델을 정하지 않는다.

첫 세션 로드, Chef CLI의 실제 명령 실행 또는 doctor 점검에서 파일이 없으면 생성한다. 기존 구형 파일은 계정·서비스 선택과 사용자 모델·effort를 보존하면서 누락된 값만 채우고 `configVersion: 1`을 기록한다. 세 런타임의 동시 초기화는 같은 잠금과 원자적 저장을 사용해 완성된 파일 하나만 발행한다. 플러그인 업데이트는 이미 저장한 모델·effort를 덮어쓰지 않는다.

전역 파일에는 다음 구조로 여섯 역할의 모델·effort를 세 런타임 모두 명시한다. 아래는 일부 필드 예시이며 실제 파일은 초기화기가 완성한다.

```json
{
  "configVersion": 1,
  "workers": {
    "codexRoles": {"dev-small": {"model": "gpt-6-luna", "effort": "high"}},
    "claudeRoles": {
      "code-reviewer": {
        "model": "claude-opus-5-5",
        "effort": "high",
        "stages": {"followup": {"model": "claude-sonnet-5-5[1m]"}}
      }
    },
    "grokRoles": {"verifier": {"model": "inherit", "effort": "low"}}
  }
}
```

역할 키는 `researcher`, `dev-small`, `dev-medium`, `verifier`, `code-reviewer`, `reviewer-small`이다. `stages`는 `initial`, `followup`, `escalated`의 선택 override이며 해당 단계의 필드가 없으면 같은 파일의 역할 기본값을 사용한다. 예를 들어 Claude 심층 리뷰의 followup 모델은 전역 파일에 Sonnet으로 명시한다. 모델을 모든 단계에서 바꾸려면 해당 stage도 함께 수정하거나 삭제한다.

프로젝트 `workers.codexRoles`·`claudeRoles`·`grokRoles`, 역할 정의 헤더의 모델·effort와 기존 `rolePolicy.model`은 공통 라우터의 모델 선택에 사용하지 않는다. 요청에 런타임별 모델 설정을 넘기면 전역 파일에서 수정하라는 오류를 반환한다. 프로젝트 어댑터는 역할 이름·지침·도구·가드·서비스 라우팅을 계속 정하며 `rolePolicy.subagents`도 유지한다. 역할별 모델을 찾을 때는 전역 파일만 읽는다.

`"inherit"`는 native 역할 또는 외부 CLI의 상속 동작을 선택한다. 외부 CLI에서는 model·effort 옵션을 생략해 해당 CLI 설정을 사용하며 다른 서비스 코디네이터의 모델을 상속하지 않는다. 빈 문자열·null·잘못된 effort·손상된 JSON·지원하지 않는 configVersion은 오류다. 이를 설치본 기본값이나 다른 모델로 숨기지 않는다.

`chef dispatch`는 `--stage initial|followup|escalated`를 받는다. 생략하면 첫 실행은 initial, bound review에 이전 리뷰가 있으면 followup이다. 독립 리뷰는 stage와 무관하게 새 맥락을 사용한다.

```text
python <plugin-root>/chef_cli.py config show
python <plugin-root>/chef_cli.py config show --runtime codex --role dev-small
python <plugin-root>/chef_cli.py config show --runtime claude --role code-reviewer --stage followup
python <plugin-root>/chef_cli.py config show --runtime codex --project <project-root>
python <plugin-root>/chef_cli.py doctor --runtime codex
python <plugin-root>/chef_cli.py config sync-native --runtime codex
```

show는 전역 파일 경로·생성/보완 여부, model·effort·필드 출처, native 등록 차이를 반환한다. 프로젝트 역할 정의가 특정 서비스에 없으면 전역 모델은 보여 주고 해당 역할의 nativeError만 표시한다. 파견 결과의 route도 선택값과 출처를 보관한다.

doctor는 전역 파일의 생성·누락 항목 보완과 형식·모델·effort·native 등록 차이를 점검한다. 이미 선택한 값을 바꾸거나 손상된 파일을 초기값으로 덮어쓰지 않는다. 완성된 파일에서 필수 항목을 지웠으면 실제 파견은 중단하고 doctor로 복구한다. 전역 config 외의 ACTIVE·어댑터·다른 사용자 파일은 자동 수정하지 않는다.

native 역할은 현재 호스트에 실제 등록된 설정을 사용한다. 전역 설정과 다르면 짧은 dispatch로 전역 설정을 적용한 CLI를 실행한다. 디스크 파일을 고친 사실만으로 열린 세션의 등록이 바뀌었다고 간주하지 않는다. 호스트 전용 도구와 다른 모델 설정을 동시에 충족할 수 없으면 미확인 범위를 반환하며 다른 모델로 조용히 우회하지 않는다.

Codex sync-native는 기존 기본 Chef 등록의 모델·effort만 전역 파일에 맞춘다. 사용자 지침이 다르면 거부하고 누락 역할·다른 파일·플러그인 캐시는 쓰지 않는다. 등록을 바꿨으면 세션을 다시 시작하고 실제 native 설정을 관찰해야 한다. `nativeObservationRequired`는 그 확인이 필요한 설정을 표시한다.

파견 시 전역 설정을 요청에 저장한다. 이후 파일 변경은 새 파견부터 적용하며 실행 중 작업·rate-limit 대체의 모델·effort는 바꾸지 않는다. 실제 실행 정보를 확인하지 못하면 설정값을 관찰된 실행값으로 보고하지 않는다.

이 계약은 Claude·Codex·Grok 공통 라우터에 적용한다. Hermes native 워커와 Hermes 전용 backend의 기존 설정 계약은 별도다.
