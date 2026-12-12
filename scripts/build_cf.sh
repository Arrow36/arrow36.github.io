#!/usr/bin/env bash
set -euo pipefail

rm -rf cf-dist
mkdir -p cf-dist

for f in \
  index.html \
  pinned.json \
  robots.txt \
  sitemap.xml \
  site.webmanifest \
  _headers \
  bgm.opus \
  bgm.m4a \
  brand-icon.png \
  apple-touch-icon.png \
  icon-512.png \
  favicon-32x32.png \
  favicon.ico; do
  if [ -f "$f" ]; then
    cp "$f" "cf-dist/$f"
  fi
done

echo "Prepared cf-dist with $(ls -1 cf-dist | wc -l) files."
