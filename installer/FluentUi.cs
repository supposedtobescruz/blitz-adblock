// Shared Fluent 2 GUI layer for the Blitz NoAds Setup and Clean windows.
//
// Compiled into both executables by scripts/build_installer.ps1; the two
// entry points keep their own pages, texts and flows, while the owner-drawn
// design tokens, primitives and window-shell helpers live here once.
//
// Built with the classic .NET Framework csc.exe, so this file sticks to C# 5
// syntax (no string interpolation, pattern matching or out variables).
using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

namespace BlitzNoAds
{
    // ---------- Fluent 2 design tokens ----------

    internal sealed class FluentPalette
    {
        public Color AppBg;
        public Color Surface;
        public Color Text;
        public Color TextSecondary;
        public Color Accent;
        public Color AccentHover;
        public Color AccentPressed;
        public Color AccentText;
        public Color Border;
        public Color Track;
        public Color Danger;
        public Color Success;
        public Color SuccessBg;
        public Color DangerBg;

        public static FluentPalette Light()
        {
            return new FluentPalette
            {
                AppBg = Color.FromArgb(243, 243, 243),
                Surface = Color.FromArgb(255, 255, 255),
                Text = Color.FromArgb(36, 36, 36),
                TextSecondary = Color.FromArgb(97, 97, 97),
                Accent = Color.FromArgb(15, 108, 189),
                AccentHover = Color.FromArgb(17, 94, 163),
                AccentPressed = Color.FromArgb(15, 84, 140),
                AccentText = Color.White,
                Border = Color.FromArgb(209, 209, 209),
                Track = Color.FromArgb(237, 235, 233),
                Danger = Color.FromArgb(197, 15, 31),
                Success = Color.FromArgb(16, 124, 16),
                SuccessBg = Color.FromArgb(223, 246, 221),
                DangerBg = Color.FromArgb(253, 231, 233)
            };
        }

        public static FluentPalette Dark()
        {
            return new FluentPalette
            {
                AppBg = Color.FromArgb(32, 32, 32),
                Surface = Color.FromArgb(44, 44, 44),
                Text = Color.FromArgb(255, 255, 255),
                TextSecondary = Color.FromArgb(212, 212, 212),
                Accent = Color.FromArgb(76, 194, 255),
                AccentHover = Color.FromArgb(102, 204, 255),
                AccentPressed = Color.FromArgb(51, 172, 230),
                AccentText = Color.FromArgb(0, 44, 77),
                Border = Color.FromArgb(82, 82, 82),
                Track = Color.FromArgb(62, 62, 62),
                Danger = Color.FromArgb(255, 99, 99),
                Success = Color.FromArgb(95, 212, 95),
                SuccessBg = Color.FromArgb(30, 58, 30),
                DangerBg = Color.FromArgb(58, 30, 32)
            };
        }

        // Windows high-contrast themes override every colour: the system
        // palette is the only one guaranteed to stay legible there.
        public static FluentPalette HighContrast()
        {
            return new FluentPalette
            {
                AppBg = SystemColors.Window,
                Surface = SystemColors.Window,
                Text = SystemColors.WindowText,
                TextSecondary = SystemColors.WindowText,
                Accent = SystemColors.Highlight,
                AccentHover = SystemColors.Highlight,
                AccentPressed = SystemColors.Highlight,
                AccentText = SystemColors.HighlightText,
                Border = SystemColors.WindowFrame,
                Track = SystemColors.Control,
                Danger = SystemColors.WindowText,
                Success = SystemColors.WindowText,
                SuccessBg = SystemColors.Window,
                DangerBg = SystemColors.Window
            };
        }

        // Single entry point for both windows: high contrast wins over the
        // light/dark app theme preference.
        public static FluentPalette ForSystem()
        {
            if (SystemInformation.HighContrast) { return HighContrast(); }
            return SystemPrefersDark() ? Dark() : Light();
        }

        public static bool SystemPrefersDark()
        {
            try
            {
                using (Microsoft.Win32.RegistryKey key = Microsoft.Win32.Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"))
                {
                    if (key != null)
                    {
                        object v = key.GetValue("AppsUseLightTheme");
                        if (v != null && Convert.ToInt32(v) == 0) { return true; }
                    }
                }
            }
            catch { }
            return false;
        }
    }

    internal static class FluentGeometry
    {
        internal static GraphicsPath RoundedRect(Rectangle r, int radius)
        {
            GraphicsPath path = new GraphicsPath();
            int d = radius * 2;
            if (d <= 0) { path.AddRectangle(r); return path; }
            path.AddArc(r.X, r.Y, d, d, 180, 90);
            path.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            path.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            path.CloseFigure();
            return path;
        }
    }

    internal sealed class FluentButton : Button
    {
        public FluentPalette Palette;
        public bool Primary;
        private bool _hover;
        private bool _down;

        public FluentButton()
        {
            FlatStyle = FlatStyle.Flat;
            FlatAppearance.BorderSize = 0;
            FlatAppearance.MouseOverBackColor = BackColor;
            FlatAppearance.MouseDownBackColor = BackColor;
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer, true);
            Font = new Font("Segoe UI", 10.5f);
            Height = 38;
            Width = 132;
            // The accessible name follows Text (ButtonBase default); the role
            // is explicit so screen readers announce owner-drawn buttons.
            AccessibleRole = AccessibleRole.PushButton;
        }

        protected override void OnMouseEnter(EventArgs e) { _hover = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { _hover = false; _down = false; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnMouseDown(MouseEventArgs e) { _down = true; Invalidate(); base.OnMouseDown(e); }
        protected override void OnMouseUp(MouseEventArgs e) { _down = false; Invalidate(); base.OnMouseUp(e); }
        protected override void OnGotFocus(EventArgs e) { Invalidate(); base.OnGotFocus(e); }
        protected override void OnLostFocus(EventArgs e) { Invalidate(); base.OnLostFocus(e); }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            Color fill;
            Color border;
            if (!Enabled)
            {
                fill = Palette.Track;
                border = Palette.Border;
            }
            else if (Primary)
            {
                fill = _down ? Palette.AccentPressed : (_hover ? Palette.AccentHover : Palette.Accent);
                border = fill;
            }
            else
            {
                fill = _down ? Palette.Track : (_hover ? Palette.AppBg : Palette.Surface);
                border = Palette.Border;
            }
            Rectangle rect = new Rectangle(0, 0, Width - 1, Height - 1);
            using (GraphicsPath path = FluentGeometry.RoundedRect(rect, 4))
            using (SolidBrush brush = new SolidBrush(fill))
            using (Pen pen = new Pen(border))
            {
                g.FillPath(brush, path);
                g.DrawPath(pen, path);
            }
            if (Focused && Enabled)
            {
                using (GraphicsPath path = FluentGeometry.RoundedRect(new Rectangle(2, 2, Width - 5, Height - 5), 4))
                using (Pen pen = new Pen(Palette.Accent, 1.6f))
                {
                    g.DrawPath(pen, path);
                }
            }
            Color textColor = !Enabled ? Palette.TextSecondary : (Primary ? Palette.AccentText : Palette.Text);
            TextRenderer.DrawText(g, Text, Font, new Rectangle(0, 0, Width, Height), textColor,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis);
        }
    }

    internal sealed class FluentCheckBox : CheckBox
    {
        public FluentPalette Palette;
        private bool _hover;

        public FluentCheckBox()
        {
            Appearance = Appearance.Normal;
            FlatStyle = FlatStyle.Flat;
            FlatAppearance.BorderSize = 0;
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.SupportsTransparentBackColor, true);
            BackColor = Color.Transparent;
            Font = new Font("Segoe UI", 10.5f);
            Height = 28;
            // The accessible name follows Text (ButtonBase default); the role
            // is explicit so screen readers announce the owner-drawn state.
            AccessibleRole = AccessibleRole.CheckButton;
        }

        protected override void OnMouseEnter(EventArgs e) { _hover = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { _hover = false; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnGotFocus(EventArgs e) { Invalidate(); base.OnGotFocus(e); }
        protected override void OnLostFocus(EventArgs e) { Invalidate(); base.OnLostFocus(e); }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            using (SolidBrush bgBrush = new SolidBrush(Palette.Surface)) { g.FillRectangle(bgBrush, ClientRectangle); }
            if (Focused)
            {
                using (GraphicsPath path = FluentGeometry.RoundedRect(new Rectangle(0, 1, Width - 1, Height - 3), 6))
                using (Pen pen = new Pen(Palette.Accent, 1.4f))
                {
                    g.DrawPath(pen, path);
                }
            }
            Rectangle box = new Rectangle(2, 5, 20, 20);
            using (GraphicsPath path = FluentGeometry.RoundedRect(box, 5))
            using (SolidBrush fill = new SolidBrush(Checked ? Palette.Accent : Palette.Surface))
            using (Pen pen = new Pen(Checked ? Palette.Accent : (_hover ? Palette.Text : Palette.TextSecondary)))
            {
                g.FillPath(fill, path);
                g.DrawPath(pen, path);
            }
            if (Checked)
            {
                using (Pen pen = new Pen(Palette.AccentText, 2.4f))
                {
                    PointF[] check = new PointF[]
                    {
                        new PointF(box.X + 4.5f, box.Y + 10.5f),
                        new PointF(box.X + 9, box.Y + 15),
                        new PointF(box.X + 16, box.Y + 5.5f)
                    };
                    g.DrawLines(pen, check);
                }
            }
            using (SolidBrush brush = new SolidBrush(Enabled ? Palette.Text : Palette.TextSecondary))
            {
                StringFormat format = new StringFormat { Alignment = StringAlignment.Near, LineAlignment = StringAlignment.Center };
                g.DrawString(Text, Font, brush, new RectangleF(32, 0, Width - 32, Height), format);
            }
        }
    }

    internal sealed class FluentProgressBar : ProgressBar
    {
        public FluentPalette Palette;
        public bool MarqueeMode;
        private int _offset;

        public FluentProgressBar()
        {
            Height = 8;
            Minimum = 0;
            Maximum = 100;
            Value = 0;
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer, true);
            AccessibleRole = AccessibleRole.ProgressBar;
        }

        public void AdvanceMarquee()
        {
            _offset = (_offset + 5) % Math.Max(Width, 1);
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            Rectangle track = new Rectangle(0, 0, Width - 1, Height - 1);
            using (GraphicsPath path = FluentGeometry.RoundedRect(track, (Height - 1) / 2))
            using (SolidBrush brush = new SolidBrush(Palette.Track))
            {
                g.FillPath(brush, path);
            }
            int fillWidth;
            int fillX = 0;
            if (MarqueeMode)
            {
                fillWidth = Math.Max(28, Width / 4);
                fillX = _offset % (Width + fillWidth) - fillWidth / 2;
                if (fillX < 0) { fillX = 0; }
                if (fillX + fillWidth > Width) { fillWidth = Width - fillX; }
            }
            else
            {
                fillWidth = (int)((double)(Width - 1) * (Value - Minimum) / Math.Max(1, (Maximum - Minimum)));
            }
            if (fillWidth > 2)
            {
                Rectangle fillRect = new Rectangle(fillX, 0, fillWidth, Height - 1);
                using (GraphicsPath path = FluentGeometry.RoundedRect(fillRect, (Height - 1) / 2))
                using (SolidBrush brush = new SolidBrush(Palette.Accent))
                {
                    g.FillPath(brush, path);
                }
            }
        }
    }

    internal sealed class GradientPanel : Panel
    {
        public Color TopColor = Color.FromArgb(11, 16, 38);
        public Color BottomColor = Color.FromArgb(42, 16, 82);

        protected override void OnPaint(PaintEventArgs e)
        {
            using (LinearGradientBrush brush = new LinearGradientBrush(ClientRectangle, TopColor, BottomColor, LinearGradientMode.Vertical))
            {
                e.Graphics.FillRectangle(brush, ClientRectangle);
            }
        }
    }

    internal sealed class CardPanel : Panel
    {
        public FluentPalette Palette;

        public CardPanel()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer, true);
        }

        protected override void OnPaintBackground(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            // One quiet elevation shadow: cards are the decision surface.
            Rectangle shadowRect = new Rectangle(0, 2, Width - 1, Height - 3);
            using (GraphicsPath path = FluentGeometry.RoundedRect(shadowRect, 8))
            using (SolidBrush brush = new SolidBrush(Color.FromArgb(22, 0, 0, 0)))
            {
                g.FillPath(brush, path);
            }
            Rectangle cardRect = new Rectangle(0, 0, Width - 1, Height - 3);
            using (GraphicsPath path = FluentGeometry.RoundedRect(cardRect, 8))
            using (SolidBrush brush = new SolidBrush(Palette.Surface))
            using (Pen pen = new Pen(Palette.Border))
            {
                g.FillPath(brush, path);
                g.DrawPath(pen, path);
            }
        }
    }

    internal sealed class StatusCircle : Panel
    {
        public bool IsError;
        public FluentPalette Palette;

        public StatusCircle()
        {
            // Purely drawn state marker; the owner sets a spoken name.
            AccessibleRole = AccessibleRole.Graphic;
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            Rectangle r = new Rectangle(2, 2, Width - 4, Height - 4);
            Color bg = IsError ? Palette.DangerBg : Palette.SuccessBg;
            Color fg = IsError ? Palette.Danger : Palette.Success;
            using (SolidBrush brush = new SolidBrush(bg))
            using (Pen pen = new Pen(fg, 2f))
            {
                g.FillEllipse(brush, r);
                g.DrawEllipse(pen, r);
            }
            using (Pen pen = new Pen(fg, 5f))
            {
                if (IsError)
                {
                    g.DrawLine(pen, Width * 0.36f, Height * 0.36f, Width * 0.64f, Height * 0.64f);
                    g.DrawLine(pen, Width * 0.64f, Height * 0.36f, Width * 0.36f, Height * 0.64f);
                }
                else
                {
                    PointF[] check = new PointF[]
                    {
                        new PointF(Width * 0.30f, Height * 0.53f),
                        new PointF(Width * 0.44f, Height * 0.67f),
                        new PointF(Width * 0.71f, Height * 0.36f)
                    };
                    g.DrawLines(pen, check);
                }
            }
        }
    }

    // ---------- shared window shell ----------

    internal static class FluentShell
    {
        // Right-hand content host: same geometry in both windows.
        internal static Panel CreateRightHost(FluentPalette palette)
        {
            return new Panel
            {
                Location = new Point(300, 0),
                Size = new Size(620, 600),
                Anchor = AnchorStyles.Top | AnchorStyles.Bottom | AnchorStyles.Left | AnchorStyles.Right,
                BackColor = palette.AppBg
            };
        }

        internal static Label MakeLabel(string text, float size, bool bold, Color color)
        {
            return new Label
            {
                BackColor = Color.Transparent,
                Text = text,
                Font = new Font("Segoe UI", size, bold ? FontStyle.Bold : FontStyle.Regular),
                ForeColor = color,
                AutoSize = true
            };
        }

        // Brand rail: identical geometry, per-window copy. High contrast
        // swaps the decorative gradient for the system highlight pair so the
        // rail text keeps a proven contrast ratio.
        internal static GradientPanel CreateBrandRail(string brandText, string taglineText, string footerText, string logoResourceName)
        {
            bool highContrast = SystemInformation.HighContrast;
            GradientPanel rail = new GradientPanel { Dock = DockStyle.Left, Width = 300 };
            if (highContrast)
            {
                rail.TopColor = SystemColors.Highlight;
                rail.BottomColor = SystemColors.Highlight;
            }

            PictureBox logo = new PictureBox { Location = new Point(80, 64), Size = new Size(140, 140), SizeMode = PictureBoxSizeMode.Zoom };
            logo.AccessibleRole = AccessibleRole.Graphic;
            try
            {
                Stream logoStream = Assembly.GetExecutingAssembly().GetManifestResourceStream(logoResourceName);
                if (logoStream != null) { using (logoStream) { logo.Image = new Bitmap(logoStream); } }
            }
            catch { }
            rail.Controls.Add(logo);

            Color brandColor = highContrast ? SystemColors.HighlightText : Color.White;
            Color taglineColor = highContrast ? SystemColors.HighlightText : Color.FromArgb(185, 192, 232);
            Color footerColor = highContrast ? SystemColors.HighlightText : Color.FromArgb(140, 150, 190);

            Label brand = MakeLabel(brandText, 19f, true, brandColor);
            brand.Location = new Point(20, 224);
            brand.Size = new Size(260, 34);
            brand.TextAlign = ContentAlignment.MiddleCenter;
            rail.Controls.Add(brand);

            Label tagline = MakeLabel(taglineText, 10.5f, false, taglineColor);
            tagline.Location = new Point(20, 262);
            tagline.Size = new Size(260, 48);
            tagline.TextAlign = ContentAlignment.TopCenter;
            rail.Controls.Add(tagline);

            Label footer = MakeLabel(footerText, 9f, false, footerColor);
            footer.Location = new Point(20, 552);
            footer.Size = new Size(260, 24);
            footer.TextAlign = ContentAlignment.MiddleCenter;
            rail.Controls.Add(footer);

            return rail;
        }

        // Log card with its read-only text box; the spoken name stays with
        // the owning window ("Installation log", "Cleanup log").
        internal static CardPanel CreateLogCard(FluentPalette palette, string accessibleName, out TextBox logBox)
        {
            CardPanel logCard = new CardPanel { Palette = palette, Location = new Point(36, 140), Size = new Size(548, 330) };
            logBox = new TextBox
            {
                Multiline = true,
                ReadOnly = true,
                ScrollBars = ScrollBars.Vertical,
                BorderStyle = BorderStyle.None,
                BackColor = palette.Surface,
                ForeColor = palette.TextSecondary,
                Font = new Font("Consolas", 9f),
                Location = new Point(12, 12),
                Size = new Size(logCard.Width - 24, logCard.Height - 24),
                AccessibleName = accessibleName
            };
            logCard.Controls.Add(logBox);
            return logCard;
        }

        internal static System.Windows.Forms.Timer CreateMarqueeTimer(Func<FluentProgressBar> barAccessor)
        {
            System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer { Interval = 30 };
            timer.Tick += delegate
            {
                FluentProgressBar bar = barAccessor();
                if (bar != null && bar.MarqueeMode) { bar.AdvanceMarquee(); }
            };
            return timer;
        }
    }

    // Page switching and the opacity fade shared by both windows. The owning
    // window supplies its own pages and default/cancel buttons; a null page
    // or button simply does not participate.
    internal sealed class FluentPageHost
    {
        private readonly Form _form;
        private readonly System.Windows.Forms.Timer _fadeTimer;

        public Panel OptionsPanel;
        public Panel ProgressPanel;
        public Panel DonePanel;
        public Panel ErrorPanel = null;
        public FluentButton OptionsAccept;
        public FluentButton OptionsCancel;
        public FluentButton ProgressCancel;
        public FluentButton DoneAccept;
        public FluentButton ErrorAccept = null;

        internal FluentPageHost(Form form)
        {
            _form = form;
            _fadeTimer = new System.Windows.Forms.Timer { Interval = 16 };
            _fadeTimer.Tick += delegate
            {
                if (form.Opacity < 1.0)
                {
                    form.Opacity = Math.Min(1.0, form.Opacity + 0.09);
                }
                else
                {
                    _fadeTimer.Stop();
                }
            };
        }

        internal void ShowPage(Panel panel, bool fade)
        {
            if (OptionsPanel != null) { OptionsPanel.Visible = panel == OptionsPanel; }
            if (ProgressPanel != null) { ProgressPanel.Visible = panel == ProgressPanel; }
            if (DonePanel != null) { DonePanel.Visible = panel == DonePanel; }
            if (ErrorPanel != null) { ErrorPanel.Visible = panel == ErrorPanel; }
            if (panel == ProgressPanel) { _form.ControlBox = false; }
            if (panel == OptionsPanel)
            {
                _form.AcceptButton = OptionsAccept;
                _form.CancelButton = OptionsCancel;
            }
            else if (panel == ProgressPanel)
            {
                _form.AcceptButton = null;
                _form.CancelButton = ProgressCancel;
            }
            else if (panel == DonePanel)
            {
                _form.AcceptButton = DoneAccept;
                _form.CancelButton = null;
            }
            else if (panel == ErrorPanel)
            {
                _form.AcceptButton = ErrorAccept;
                _form.CancelButton = null;
            }
            if (fade)
            {
                _form.Opacity = 0.55;
                _fadeTimer.Start();
            }
        }
    }
}
