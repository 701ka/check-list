"""index.html uchun Tailwind CSS'ni build qilib, sahifaning o'ziga joylaydi (CDN o'rniga).

Nima uchun: cdn.tailwindcss.com ~300 KB JS yuklaydi va CSS'ni har ochilishda brauzerda yaratadi.
Oldindan build qilingan CSS ancha kichik va sahifa darhol chiziladi.

Ishlatish (index.html'ga yangi Tailwind klass qo'shgandan keyin qayta ishga tushiring):
    1. Tailwind v3 standalone CLI'ni yuklab oling:
       https://github.com/tailwindlabs/tailwindcss/releases/tag/v3.4.17
       (masalan tailwindcss-windows-x64.exe yoki tailwindcss-linux-x64)
    2. python tools/build_css.py <tailwind-cli-yo'li>
"""
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = os.path.join(ROOT, "index.html")
START, END = "/* tailwind:start */", "/* tailwind:end */"

CONFIG = """module.exports = {
  content: [%(content)s],
  darkMode: 'class',
  theme: {
    extend: {
      colors: {
        brand: {
          50: 'var(--brand-50, #eef2ff)',
          100: 'var(--brand-100, #e0e7ff)',
          500: 'var(--brand-500, #6366f1)',
          600: 'var(--brand-600, #4f46e5)',
          700: 'var(--brand-700, #4338ca)',
        }
      }
    }
  }
};
"""


def main():
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    cli = sys.argv[1]

    with open(INDEX, encoding="utf-8") as f:
        html = f.read()
    if START not in html or END not in html:
        sys.exit(f"index.html ichida {START} ... {END} belgilari topilmadi")

    # Skanerlash uchun allaqachon joylangan CSS'ni olib tashlaymiz (u klass nomlarini "ifloslantirmasin")
    pattern = re.compile(re.escape(START) + r".*?" + re.escape(END), re.S)
    source_only = pattern.sub(START + END, html)

    with tempfile.TemporaryDirectory() as tmp:
        content_path = os.path.join(tmp, "content.html")
        with open(content_path, "w", encoding="utf-8") as f:
            f.write(source_only)
        config_path = os.path.join(tmp, "tailwind.config.js")
        with open(config_path, "w", encoding="utf-8") as f:
            f.write(CONFIG % {"content": repr(content_path.replace("\\", "/"))})
        input_path = os.path.join(tmp, "input.css")
        with open(input_path, "w", encoding="utf-8") as f:
            f.write("@tailwind base;\n@tailwind components;\n@tailwind utilities;\n")
        out_path = os.path.join(tmp, "out.css")
        subprocess.run([cli, "-c", config_path, "-i", input_path, "-o", out_path, "--minify"], check=True)
        with open(out_path, encoding="utf-8") as f:
            css = f.read().strip()

    new_html = pattern.sub(lambda _: START + css + END, html)
    with open(INDEX, "w", encoding="utf-8", newline="") as f:
        f.write(new_html)
    print(f"OK: {len(css) / 1024:.1f} KB CSS index.html ichiga joylandi")


if __name__ == "__main__":
    main()
