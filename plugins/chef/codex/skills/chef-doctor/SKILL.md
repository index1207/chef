---
name: chef-doctor
description: chef 설치와 어댑터 상태를 점검하고 전역 config가 없으면 생성·누락 보완한다(python 스텁, HAN_ADAPTERS_DIR·레지스트리, 어댑터·local.json 문제, guard-cases, ACTIVE 끊김 의심, Unity 경로, 저장소와 설치본 버전). "chef doctor", "chef 점검", "가드 안 도는 것 같아", "$chef:chef-doctor" 요청에 사용한다. 전역 config 초기화·누락 보완 외에는 고치거나 닫지 않는다.
---

# Codex doctor

실행 전에 [공통 절차](../../../shared/skills/doctor.md) 전체를 읽는다. 공통 단계·승인 범위·독립성·증거 요구는 그 문서 한곳에서 관리한다. 이 파일은 런타임 실행 차이만 정한다.

`<plugin-root>`는 이 SKILL.md에서 세 단계 위인 플러그인 폴더다. 실제 절대 경로를 확인한다.

## 실행 계약

- 현재 셸 도구에서 실행한다.
- 어댑터 검색은 [공통 계약](../chef-mission/references/adapter-schema.md)의 Codex 절이며 사용자 승인 후 미션 처리는 `$chef:chef-mission`으로 한다.
