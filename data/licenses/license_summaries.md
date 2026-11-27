# 오픈소스 라이선스 요약

> 이 문서는 각 라이선스의 **핵심 조건 요약**이에요. 법률 자문이 아니고, 판단의 최종 근거는 원문이에요.
> 원문: SPDX 라이선스 목록 https://spdx.org/licenses/ (각 항목의 링크)
> 원문 파일: `data/licenses/originals/<SPDX ID>.txt` (SPDX license-list-data 저장소의 text 폴더에서 2026-11-26에 받음: https://github.com/spdx/license-list-data)
> 회사에서 쓸 수 있는지는 이 요약이 아니라 사내 정책(POL-SW-001) 3장의 분류로 정해요.

## MIT
- 원문: https://spdx.org/licenses/MIT.html
- 성격: 허용형(permissive)
- 조건: 저작권 고지와 라이선스 문구를 복사본에 남겨야 해요.
- 수정·상업적 사용·재배포: 모두 가능해요. 소스 공개 의무가 없어요.

## BSD-3-Clause
- 원문: https://spdx.org/licenses/BSD-3-Clause.html
- 성격: 허용형
- 조건: 저작권 고지와 라이선스 문구를 남기고, 저작권자 이름을 홍보에 허락 없이 쓰지 않아요.
- 소스 공개 의무가 없어요.

## Apache-2.0
- 원문: https://spdx.org/licenses/Apache-2.0.html
- 성격: 허용형, 특허 허락 조항 포함
- 조건: 라이선스 사본과 NOTICE 파일을 함께 배포하고, 수정한 파일에는 수정했다는 표시를 남겨요.
- 소스 공개 의무가 없어요.

## LGPL-2.1
- 원문: https://spdx.org/licenses/LGPL-2.1-only.html (`-or-later` 변형: https://spdx.org/licenses/LGPL-2.1-or-later.html)
- 성격: 약한 카피레프트
- 조건: 라이브러리 자체를 수정해 배포하면 그 수정분의 소스를 공개해야 해요. 라이브러리를 동적으로 연결해 쓰는 프로그램은 보통 자기 소스를 공개하지 않아도 되지만, 사용자가 라이브러리를 바꿔 끼울 수 있어야 해요.
- 사내 정책상 **승인 필요**예요.

## GPL-3.0
- 원문: https://spdx.org/licenses/GPL-3.0-only.html (`-or-later` 변형: https://spdx.org/licenses/GPL-3.0-or-later.html)
- 성격: 강한 카피레프트
- 조건: GPL 코드를 포함하거나 연결한 프로그램을 배포하면 전체 소스를 GPL로 공개해야 해요.
- 사내 정책상 **금지**예요. 사내 도구도 예외가 아니에요.

## AGPL-3.0
- 원문: https://spdx.org/licenses/AGPL-3.0-only.html
- 성격: 강한 카피레프트, 네트워크 조항 포함
- 조건: GPL 조건에 더해, 네트워크로 서비스만 제공해도 사용자에게 소스를 제공해야 해요.
- 사내 정책상 **금지**예요.

## PSF-2.0
- 원문: https://spdx.org/licenses/PSF-2.0.html
- 성격: 허용형 (Python 라이선스)
- 사내 정책상 **허용**이에요.
