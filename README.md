# 장대양봉 스캐너

평일 16:10(KST)마다 전 종목을 스캔해서, 장대양봉이 나온 날(D0)부터 5일차(D+5)까지의
종목을 모바일 페이지(docs/index.html)로 만들어요.

## 장대양봉 조건 (출현일 기준)
1. 거래대금: 페이지에서 2천억 / 1천억 / 500억 / 200억 중 선택 (기본 2천억)
2. 전일 종가 또는 시가 대비 +20% 이상
3. 종가 > 볼린저밴드(20, 2) 상단
4. 5일 이평 > 20일 이평

수치는 scanner.py 맨 위 "설정" 부분에서 바꿀 수 있어요.

## GitHub에 올리기 (처음 한 번, PC 브라우저 권장)
1. github.com 에서 새 저장소(New repository)를 만들어요. Public이어야 무료로 Pages를 쓸 수 있어요.
2. 이 폴더의 파일을 전부 업로드해요 (Add file → Upload files, 폴더째 끌어다 놓기).
   - `.github/workflows/scan.yml` 이 꼭 같은 경로로 올라가야 해요. 숨김 폴더라 빠지기 쉬우니,
     안 보이면 Add file → Create new file 에서 파일 이름에 `.github/workflows/scan.yml` 을 입력하고 내용을 붙여 넣어요.
3. Actions 탭 → "장대양봉 스캔" → Run workflow 로 한 번 실행해요 (10~20분).
4. Settings → Pages → Source: Deploy from a branch → Branch: main, 폴더: /docs → Save.
5. 1~2분 뒤 `https://<아이디>.github.io/<저장소이름>/` 주소가 생겨요. 폰에서 이 주소를 홈 화면에 추가하면 앱처럼 쓸 수 있어요.

## PC에서 바로 돌려 보기
```
pip install -r requirements.txt
python scanner.py                                   # 전 종목
python scanner.py 466100 289080 402030 064400       # 일부 종목만 (빠른 확인용)
```
결과는 docs/index.html 이에요.
