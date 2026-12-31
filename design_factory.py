name: Aktuel Brosur Botu

on:
  schedule:
    - cron: "0 7,12,17 * * *"
  workflow_dispatch:
    inputs:
      allow_incomplete:
        description: "Eksik sayfa olsa da yayinla (1 veya 0)"
        required: false
        default: "0"
        type: string

permissions:
  contents: write

jobs:
  run-bot:
    runs-on: ubuntu-latest
    steps:
      - name: Depoyu Cek
        uses: actions/checkout@v4
        with:
          fetch-depth: 1

      - name: Python Kur
        uses: actions/setup-python@v5
        with:
          python-version: "3.11"

      - name: Bagimliliklari Kur
        run: |
          python -m pip install --upgrade pip
          pip install requests beautifulsoup4 pillow

      - name: Avci (Brosur Kuyrugu)
        run: python scraper.py

      - name: Tasarim Fabrikasi
        run: python design_factory.py

      - name: Manifest Kontrol
        run: |
          echo "=== MANIFEST ==="
          cat output_media/manifest.json || true

      - name: Yayin Motoru
        env:
          IG_USER_ID: ${{ secrets.IG_USER_ID }}
          IG_ACCESS_TOKEN: ${{ secrets.IG_ACCESS_TOKEN }}
          IG_GRAPH_HOST: ${{ vars.IG_GRAPH_HOST }}
          PUBLIC_MEDIA_BASE_URL: ${{ vars.PUBLIC_MEDIA_BASE_URL }}
          ALLOW_INCOMPLETE_PUBLISH: ${{ github.event.inputs.allow_incomplete || '0' }}
        run: python publisher.py

      - name: Degisiklikleri Kaydet
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add -A
          if ! git diff --staged --quiet; then
            git commit -m "chore: paylasim is gecmise islendi ve kuyruk ilerletildi"
            git push
          else
            echo "Commit edilecek degisiklik yok."
          fi
