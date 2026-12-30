"""Check UI mode selection, 2 languages and archive dispatch without showing a window."""
from pathlib import Path
import os
import sys
import tempfile
import tkinter as tk
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from gui import lightpress_gui as mod


def main():
    with tempfile.TemporaryDirectory(prefix='LightPress-') as tmp:
        os.environ['APPDATA'] = tmp
        root = tk.Tk()
        root.withdraw()
        try:
            app = mod.App(root)
            root.update_idletasks()
            assert app.level == '5' and app.backend == 'gpu'
            print('Native drag handler registered:', app._drop_ready)
            assert app.core and app.pack
            for w, h in ((490, 480), (620, 560), (900, 700)):
                app.cv.winfo_width = lambda: w
                app.cv.winfo_height = lambda: h
                for lang in ('zh', 'en'):
                    mod.set_language(lang)
                    app._render()
                    for i in range(1, 6):
                        x, y, x2, y2 = app._rects['level:' + str(i)]
                        assert 0 < x < x2 < w and 0 < y < y2 < h
                        app._on_click(SimpleNamespace(x=(x+x2)/2, y=(y+y2)/2))
                        assert app.level == str(i)
                    for mode in ('legacy', 'cpu', 'gpu'):
                        x, y, x2, y2 = app._rects['mode:' + mode]
                        app._on_click(SimpleNamespace(x=(x+x2)/2, y=(y+y2)/2))
                        assert app.backend == mode
                        assert app._output_path().endswith('.zp' if mode == 'legacy' else '.zpg')
            print('Layout and click targets OK')
            inp = Path(tmp) / '测试.raw'
            inp.write_bytes(bytes(range(256)) * 16384)
            for mode in ('gpu', 'cpu', 'legacy'):
                dst = Path(tmp) / (mode + ('.zp' if mode == 'legacy' else '.zpg'))
                token = object()
                app._cw('core', app.core, str(inp), str(dst), '', False, 4, '5', mode, token)
                while True:
                    item = app._uiq.get(timeout=3)
                    if item[0] == 'done':
                        result = item[1]
                        break
                assert result['ok'] and result['token'] is token
                assert mod.archive_kind(dst) == 'core'
                print(mode, result.get('backend', 'compatible'), result['out'])
                out = Path(tmp) / ('extract_' + mode)
                app._dw(app.core, str(dst), str(out), '', False, token)
                assert (out / inp.name).read_bytes() == inp.read_bytes()
                while not app._uiq.empty():
                    app._uiq.get_nowait()
        finally:
            root.destroy()
    print('GUI PASS')


if __name__ == '__main__':
    main()
