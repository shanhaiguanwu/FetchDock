"""Caption popups keep the existing entries and the window colors."""
import unittest
import tkinter as tk

from fetchdock.caption_menu import CaptionMenu
from fetchdock.ui_theme import FONTS, PALETTES


def _rgb(value):
    if isinstance(value, str):
        parts = value.replace(",", " ").split()
        return tuple(int(part) for part in parts)
    return tuple(int(part) for part in value)


class CaptionMenuTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.menu = CaptionMenu(
            self.root, tearoff=0,
            background=PALETTES["dark"][0], foreground=PALETTES["dark"][1],
            activebackground=PALETTES["dark"][1], activeforeground=PALETTES["dark"][0],
            disabledforeground=PALETTES["dark"][1], font=FONTS["body"])

    def tearDown(self):
        try:
            self.menu.unpost()
        except tk.TclError:
            pass
        self.root.destroy()

    def test_entries_and_plate_use_the_window_colors(self):
        self.menu.add_command(label="恢复断点任务")
        self.menu.add_command(label="+  代理与自动续链")
        self.menu.entryconfigure(1, label="−  收起高级设置")
        self.assertEqual(self.menu.entrycget(1, "label"), "−  收起高级设置")
        self.menu.entryconfigure(1, label="+  代理与自动续链")
        self.assertEqual(self.root.cget("menu"), "")
        width, height = self.menu._render()
        plate = self.menu._plate
        self.assertGreater(width, 80)
        self.assertGreater(height, 40)
        self.assertEqual(_rgb(plate.get(0, 0)), (1, 1, 1))
        self.assertEqual(_rgb(plate.get(width // 2, 0)), (255, 255, 240))
        self.assertEqual(_rgb(plate.get(width // 2, height // 2)), (0x24, 0x24, 0x24))
        labels = [row["entry"]["label"] for row in self.menu._rows]
        self.assertEqual(labels, ["恢复断点任务", "+  代理与自动续链"])

    def test_check_is_ivory_and_hover_keeps_the_label(self):
        flag = tk.BooleanVar(self.root, True)
        self.menu.add_checkbutton(label="浏览器增强", variable=flag)
        self.menu._render()
        image = self.menu._check_image(True, "#242424")
        bend = round(image.width() * .42)
        y = round(image.width() * .62)
        self.assertEqual(_rgb(image.get(bend, y)), (255, 255, 240))
        self.assertEqual(_rgb(image.get(image.width() // 2, 2)), (0x24, 0x24, 0x24))
        self.menu._set_hover(0)
        label = self.menu._row_widgets[0][0]
        self.assertEqual(label.cget("text"), "浏览器增强")
        self.assertEqual(label.cget("fg"), "#242424")
        self.assertEqual(label.cget("bg"), "#FFFFF0")

    def test_separator_is_a_rule_and_not_a_command(self):
        self.menu.add_command(label="恢复断点任务")
        self.menu.add_separator()
        self.menu.add_command(label="+  代理与自动续链")
        self.assertEqual(len(self.menu.entries), 2)
        self.assertEqual(self.menu.entrycget(0, "label"), "恢复断点任务")
        self.assertEqual(self.menu.entrycget(1, "label"), "+  代理与自动续链")
        self.menu._render()
        rules = self.menu._canvas.find_withtag("rule")
        self.assertEqual(len(rules), 1)
        self.assertEqual(self.menu._canvas.itemcget(rules[0], "fill"), "#FFFFF0")
        top, bottom = self.menu._rows[0]["y1"], self.menu._rows[1]["y0"]
        rule_y = self.menu._rule_ys[0]
        self.assertGreater(rule_y, top)
        self.assertLess(rule_y, bottom)

    def test_checkbutton_toggles_then_runs_the_command(self):
        seen = []
        flag = tk.BooleanVar(self.root, False)
        self.menu.add_checkbutton(label="浏览器增强", variable=flag,
                                  command=lambda: seen.append(flag.get()))
        self.menu.add_command(label="未启动", state="disabled")
        self.menu._activate(self.menu.entries[0])
        self.assertTrue(flag.get())
        self.assertEqual(seen, [True])
        self.assertFalse(self.menu.posted)
        self.menu.posted = True
        self.menu._activate(self.menu.entries[1])
        self.assertTrue(flag.get())
        self.assertEqual(seen, [True])

    def test_popup_posts_without_a_menu_bar(self):
        self.menu.add_command(label="恢复断点任务", command=lambda: None)
        self.root.deiconify()
        self.root.geometry("480x320+40+40")
        self.root.update()
        self.menu.tk_popup(80, 80)
        self.root.update()
        self.assertTrue(self.menu.posted)
        self.assertTrue(self.menu._win.winfo_viewable())
        self.assertEqual(self.root.cget("menu"), "")
        self.assertEqual(self.menu.cget("background"), "#242424")
        self.assertEqual(self.menu.cget("foreground"), "#FFFFF0")
        self.menu.configure(background="#FFFFF0", foreground="#242424",
                            activebackground="#242424", activeforeground="#FFFFF0")
        self.assertEqual(self.menu.cget("background"), "#FFFFF0")
        self.assertEqual(_rgb(self.menu._plate.get(self.menu._width // 2, self.menu._height // 2)),
                         (255, 255, 240))
        self.menu.unpost()
        self.assertFalse(self.menu.posted)
