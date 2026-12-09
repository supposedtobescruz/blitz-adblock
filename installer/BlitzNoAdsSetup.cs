// Self-elevating bootstrapper for Blitz NoAds.
//
// Built with the classic .NET Framework csc.exe, so this file sticks to C# 5
// syntax (no string interpolation, pattern matching or out variables).
//
// The app payload is embedded as the managed resource "PayloadZip". On a normal
// interactive run a Fluent 2-styled GUI collects options and drives the same
// backend (extract payload, run scripts\install.ps1). --silent, --dry-run and
// --no-gui keep the original console flow for automation and smoke tests, so
// no GUI ever blocks a scripted run. --dry-run extracts and runs nothing.
using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("Blitz NoAds Setup")]
[assembly: AssemblyCompany("BlitzNoAds")]
[assembly: AssemblyProduct("Blitz NoAds")]
[assembly: AssemblyDescription("Installer for Blitz NoAds (blocks Blitz.gg in-app ads on Windows)")]

namespace BlitzNoAds
{
    internal static class Setup
    {
        // Kept in sync with pyproject.toml by hand; shown in the GUI footer.
        internal const string Version = "0.1.0";

        [STAThread]
        public static int Main(string[] args)
        {
            bool dryRun = false;
            bool silent = false;
            bool noGui = false;
            for (int i = 0; i < args.Length; i++)
            {
                if (string.Equals(args[i], "--dry-run", StringComparison.OrdinalIgnoreCase)) { dryRun = true; }
                else if (string.Equals(args[i], "--silent", StringComparison.OrdinalIgnoreCase)) { silent = true; }
                else if (string.Equals(args[i], "--no-gui", StringComparison.OrdinalIgnoreCase)) { noGui = true; }
            }

            try
            {
                if (!dryRun && !silent && !noGui && Environment.UserInteractive)
                {
                    Application.EnableVisualStyles();
                    Application.SetCompatibleTextRenderingDefault(false);
                    using (SetupForm form = new SetupForm())
                    {
                        Application.Run(form);
                        return form.ExitCode;
                    }
                }
                return Run(dryRun, silent);
            }
            catch (Exception ex)
            {
                if (dryRun || silent || noGui)
                {
                    Console.Error.WriteLine("error: " + ex);
                    return 1;
                }
                MessageBox.Show(
                    "Installation failed.\n\n" + ex.Message,
                    "Blitz NoAds Setup",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
                return 1;
            }
        }

        internal static string GetInstallDir()
        {
            return Path.Combine(
                Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "BlitzNoAds"),
                "app");
        }

        private static int Run(bool dryRun, bool silent)
        {
            string installDir = GetInstallDir();

            Stream payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("PayloadZip");
            if (payload == null)
            {
                throw new InvalidOperationException("Embedded payload missing (PayloadZip).");
            }

            using (payload)
            {
                if (dryRun)
                {
                    Console.WriteLine("Blitz NoAds setup (dry run)");
                    Console.WriteLine("installDir: " + installDir);
                    if (!dryRunReport(payload)) { return 1; }
                    return 0;
                }

                ExtractPayload(payload, installDir, null);
                Console.WriteLine("payload extracted to " + installDir);

                string buildDir = Path.Combine(installDir, "build");
                Directory.CreateDirectory(buildDir);
                string logPath = Path.Combine(buildDir, "install.log");

                string installScript = Path.Combine(Path.Combine(installDir, "scripts"), "install.ps1");
                if (!File.Exists(installScript))
                {
                    throw new FileNotFoundException("install.ps1 missing after extraction.", installScript);
                }

                bool createDesktopShortcut = true;
                if (!silent)
                {
                    createDesktopShortcut = PromptDesktopShortcut();
                }

                int exitCode = RunInstaller(installDir, installScript, logPath, !createDesktopShortcut, false, null);
                if (exitCode != 0)
                {
                    if (!silent)
                    {
                        MessageBox.Show(
                            "Installation failed (install.ps1 exit code " + exitCode + ").\n\nSee log:\n" + logPath,
                            "Blitz NoAds Setup",
                            MessageBoxButtons.OK,
                            MessageBoxIcon.Error);
                    }
                    return 1;
                }

                if (silent)
                {
                    Console.WriteLine("[setup] installation complete (silent)");
                    return 0;
                }

                DialogResult answer = MessageBox.Show(
                    "Blitz NoAds installed to:\n" + installDir + "\n\nLaunch Blitz now?",
                    "Blitz NoAds Setup",
                    MessageBoxButtons.YesNo,
                    MessageBoxIcon.Information);
                if (answer == DialogResult.Yes)
                {
                    try { LaunchBlitz(installScript); }
                    catch (Exception ex)
                    {
                        MessageBox.Show(
                            "Installation finished, but Blitz could not be launched:\n\n" + ex.Message,
                            "Blitz NoAds Setup",
                            MessageBoxButtons.OK,
                            MessageBoxIcon.Warning);
                    }
                }
                return 0;
            }
        }

        private static bool PromptDesktopShortcut()
        {
            Console.Write("Create desktop shortcut? [Y/n]: ");
            string answer;
            try { answer = Console.ReadLine(); }
            catch (IOException) { return true; }
            if (string.IsNullOrWhiteSpace(answer)) { return true; }
            answer = answer.Trim().ToLowerInvariant();
            return !(answer == "n" || answer == "no");
        }

        private static bool dryRunReport(Stream payload)
        {
            using (ZipArchive archive = new ZipArchive(payload, ZipArchiveMode.Read))
            {
                Console.WriteLine("payload entries: " + archive.Entries.Count);
                int shown = 0;
                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    if (string.IsNullOrEmpty(entry.FullName)) { continue; }
                    Console.WriteLine("  " + entry.FullName);
                    shown++;
                    if (shown >= 5) { break; }
                }
            }
            return true;
        }

        internal static void ExtractPayload(Stream payload, string installDir, Action<int> progress)
        {
            string root = Path.GetFullPath(installDir);
            if (!root.EndsWith(Path.DirectorySeparatorChar.ToString(), StringComparison.Ordinal))
            {
                root += Path.DirectorySeparatorChar;
            }
            Directory.CreateDirectory(installDir);

            using (ZipArchive archive = new ZipArchive(payload, ZipArchiveMode.Read))
            {
                int total = archive.Entries.Count;
                int done = 0;
                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    if (entry.FullName.EndsWith("/", StringComparison.Ordinal) ||
                        entry.FullName.EndsWith("\\", StringComparison.Ordinal))
                    {
                        continue;
                    }

                    string relative = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                    string fullPath = Path.GetFullPath(Path.Combine(installDir, relative));
                    if (!fullPath.StartsWith(root, StringComparison.OrdinalIgnoreCase))
                    {
                        throw new InvalidDataException("Unsafe zip entry escapes the install directory: " + entry.FullName);
                    }

                    string parent = Path.GetDirectoryName(fullPath);
                    if (!string.IsNullOrEmpty(parent)) { Directory.CreateDirectory(parent); }
                    if (File.Exists(fullPath)) { File.Delete(fullPath); }
                    entry.ExtractToFile(fullPath, true);
                    done++;
                    if (progress != null && total > 0) { progress(done * 100 / total); }
                }
            }
        }

        internal static int RunInstaller(string installDir, string installScript, string logPath, bool skipDesktopShortcut, bool skipIfeo, Action<string> onLine)
        {
            string powershell = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.System),
                "WindowsPowerShell\\v1.0\\powershell.exe");
            if (!File.Exists(powershell)) { powershell = "powershell.exe"; }

            ProcessStartInfo info = new ProcessStartInfo();
            info.FileName = powershell;
            info.Arguments = "-NoProfile -ExecutionPolicy Bypass -File \"" + installScript + "\"";
            if (skipDesktopShortcut) { info.Arguments += " -SkipDesktopShortcut"; }
            if (skipIfeo) { info.Arguments += " -SkipIfeo"; }
            info.WorkingDirectory = installDir;
            info.UseShellExecute = false;
            info.RedirectStandardOutput = true;
            info.RedirectStandardError = true;
            info.CreateNoWindow = true;

            using (StreamWriter log = new StreamWriter(logPath, false, new UTF8Encoding(false)))
            {
                log.AutoFlush = true;
                log.WriteLine("[setup] running " + installScript);
                object gate = new object();
                DataReceivedEventHandler handler = delegate(object sender, DataReceivedEventArgs e)
                {
                    if (e.Data == null) { return; }
                    lock (gate)
                    {
                        log.WriteLine(e.Data);
                        if (onLine != null) { onLine(e.Data); }
                        else { Console.WriteLine(e.Data); }
                    }
                };

                Process process = new Process();
                process.StartInfo = info;
                process.OutputDataReceived += handler;
                process.ErrorDataReceived += handler;
                process.Start();
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                process.WaitForExit();
                process.WaitForExit();
                int exitCode = process.ExitCode;
                lock (gate) { log.WriteLine("[setup] install.ps1 exit code " + exitCode); }
                process.Dispose();
                return exitCode;
            }
        }

        internal static void LaunchBlitz(string installScript)
        {
            string launcher = Path.Combine(Path.GetDirectoryName(installScript), "launch_noads.ps1");
            if (!File.Exists(launcher))
            {
                throw new FileNotFoundException("launcher missing after install.", launcher);
            }

            string powershell = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.System),
                "WindowsPowerShell\\v1.0\\powershell.exe");
            if (!File.Exists(powershell)) { powershell = "powershell.exe"; }

            ProcessStartInfo info = new ProcessStartInfo();
            info.FileName = powershell;
            info.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File \"" + launcher + "\"";
            info.UseShellExecute = true;
            info.WindowStyle = ProcessWindowStyle.Hidden;
            Process.Start(info);
        }
    }

    // ---------- Fluent 2-style GUI (WinForms, owner-drawn) ----------

    internal sealed class FluentPalette
    {
        public Color AppBg;
        public Color Surface;
        public Color Text;
        public Color TextSecondary;
        public Color Accent;
        public Color AccentHover;
        public Color AccentPressed;
        public Color Border;
        public Color Track;
        public Color Danger;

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
                Border = Color.FromArgb(209, 209, 209),
                Track = Color.FromArgb(237, 235, 233),
                Danger = Color.FromArgb(197, 15, 31)
            };
        }

        public static FluentPalette Dark()
        {
            return new FluentPalette
            {
                AppBg = Color.FromArgb(32, 32, 32),
                Surface = Color.FromArgb(44, 44, 44),
                Text = Color.FromArgb(255, 255, 255),
                TextSecondary = Color.FromArgb(200, 200, 200),
                Accent = Color.FromArgb(76, 194, 255),
                AccentHover = Color.FromArgb(102, 204, 255),
                AccentPressed = Color.FromArgb(51, 172, 230),
                Border = Color.FromArgb(82, 82, 82),
                Track = Color.FromArgb(62, 62, 62),
                Danger = Color.FromArgb(255, 99, 99)
            };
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
            Height = 36;
            Width = 128;
        }

        protected override void OnMouseEnter(EventArgs e) { _hover = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { _hover = false; _down = false; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnMouseDown(MouseEventArgs e) { _down = true; Invalidate(); base.OnMouseDown(e); }
        protected override void OnMouseUp(MouseEventArgs e) { _down = false; Invalidate(); base.OnMouseUp(e); }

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
            using (GraphicsPath path = RoundedRect(new Rectangle(0, 0, Width - 1, Height - 1), 6))
            using (SolidBrush brush = new SolidBrush(fill))
            using (Pen pen = new Pen(border))
            {
                g.FillPath(brush, path);
                g.DrawPath(pen, path);
            }
            Color textColor = !Enabled ? Palette.TextSecondary : (Primary ? Color.White : Palette.Text);
            TextRenderer.DrawText(g, Text, Font, new Rectangle(0, 0, Width, Height), textColor,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis);
        }

        internal static GraphicsPath RoundedRect(Rectangle r, int radius)
        {
            GraphicsPath path = new GraphicsPath();
            int d = radius * 2;
            path.AddArc(r.X, r.Y, d, d, 180, 90);
            path.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            path.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            path.CloseFigure();
            return path;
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
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer, true);
            Font = new Font("Segoe UI", 10f);
            Height = 26;
        }

        protected override void OnMouseEnter(EventArgs e) { _hover = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { _hover = false; Invalidate(); base.OnMouseLeave(e); }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            Rectangle box = new Rectangle(1, 4, 18, 18);
            using (GraphicsPath path = FluentButton.RoundedRect(box, 4))
            using (SolidBrush fill = new SolidBrush(Checked ? Palette.Accent : Palette.Surface))
            using (Pen pen = new Pen(Checked ? Palette.Accent : (_hover ? Palette.Text : Palette.TextSecondary)))
            {
                g.FillPath(fill, path);
                g.DrawPath(pen, path);
            }
            if (Checked)
            {
                using (Pen pen = new Pen(Color.White, 2.2f))
                {
                    PointF[] check = new PointF[]
                    {
                        new PointF(box.X + 4, box.Y + 10),
                        new PointF(box.X + 8, box.Y + 14),
                        new PointF(box.X + 15, box.Y + 5)
                    };
                    g.DrawLines(pen, check);
                }
            }
            using (SolidBrush brush = new SolidBrush(Enabled ? Palette.Text : Palette.TextSecondary))
            {
                g.DrawString(Text, Font, brush, new RectangleF(28, 0, Width - 28, Height));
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
            Height = 6;
            Minimum = 0;
            Maximum = 100;
            Value = 0;
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer, true);
        }

        public void AdvanceMarquee()
        {
            _offset = (_offset + 4) % Math.Max(Width, 1);
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            Rectangle track = new Rectangle(0, 0, Width - 1, Height - 1);
            using (GraphicsPath path = FluentButton.RoundedRect(track, (Height - 1) / 2))
            using (SolidBrush brush = new SolidBrush(Palette.Track))
            {
                g.FillPath(brush, path);
            }
            int fillWidth;
            int fillX = 0;
            if (MarqueeMode)
            {
                fillWidth = Math.Max(24, Width / 4);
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
                using (GraphicsPath path = FluentButton.RoundedRect(fillRect, (Height - 1) / 2))
                using (SolidBrush brush = new SolidBrush(Palette.Accent))
                {
                    g.FillPath(brush, path);
                }
            }
        }
    }

    internal sealed class CheckCircle : Panel
    {
        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            Rectangle r = new Rectangle(2, 2, Width - 4, Height - 4);
            using (SolidBrush brush = new SolidBrush(Color.FromArgb(223, 246, 221)))
            using (Pen pen = new Pen(Color.FromArgb(16, 124, 16), 2f))
            {
                g.FillEllipse(brush, r);
                g.DrawEllipse(pen, r);
            }
            using (Pen pen = new Pen(Color.FromArgb(16, 124, 16), 5f))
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

    internal sealed class SetupForm : Form
    {
        private readonly FluentPalette _pal;
        private readonly string _installDir;
        private readonly string _logPath;
        private readonly BackgroundWorker _worker;
        private Panel _optionsPanel;
        private Panel _progressPanel;
        private Panel _donePanel;
        private Panel _errorPanel;
        private Label _statusLabel;
        private Label _errorLabel;
        private TextBox _logBox;
        private FluentProgressBar _bar;
        private FluentButton _btnPrimary;
        private FluentButton _btnSecondary;
        private FluentCheckBox _chkDesktop;
        private FluentCheckBox _chkIfeo;
        private FluentCheckBox _chkLaunch;
        private Timer _marqueeTimer;
        private string _installScript;
        private string _skipShortcutArg;
        private bool _skipIfeo;

        public int ExitCode { get; private set; }

        public SetupForm()
        {
            _pal = FluentPalette.SystemPrefersDark() ? FluentPalette.Dark() : FluentPalette.Light();
            _installDir = Setup.GetInstallDir();
            _logPath = Path.Combine(Path.Combine(_installDir, "build"), "install.log");

            Text = "Blitz NoAds Setup";
            ClientSize = new Size(880, 560);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = _pal.Surface;
            Font = new Font("Segoe UI", 10f);
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); }
            catch { }

            Panel header = new Panel { Dock = DockStyle.Top, Height = 84, BackColor = _pal.Surface };
            PictureBox logo = new PictureBox { Location = new Point(24, 18), Size = new Size(48, 48), SizeMode = PictureBoxSizeMode.Zoom };
            try
            {
                Stream logoStream = Assembly.GetExecutingAssembly().GetManifestResourceStream("BlitzLogoPng");
                if (logoStream != null) { using (logoStream) { logo.Image = new Bitmap(logoStream); } }
            }
            catch { }
            header.Controls.Add(logo);
            Label title = new Label
            {
                Text = "Blitz NoAds Setup",
                Font = new Font("Segoe UI", 16f, FontStyle.Bold),
                ForeColor = _pal.Text,
                Location = new Point(88, 16),
                AutoSize = true
            };
            Label subtitle = new Label
            {
                Text = "Block Blitz.gg in-app ads — scoped to Blitz only",
                Font = new Font("Segoe UI", 10f),
                ForeColor = _pal.TextSecondary,
                Location = new Point(90, 50),
                AutoSize = true
            };
            header.Controls.Add(title);
            header.Controls.Add(subtitle);
            Controls.Add(header);

            Panel divider = new Panel { Dock = DockStyle.Top, Height = 1, BackColor = _pal.Border };
            Controls.Add(divider);
            divider.BringToFront();

            Panel footerBar = new Panel { Dock = DockStyle.Bottom, Height = 68, BackColor = _pal.Surface, Padding = new Padding(24, 14, 24, 14) };
            Label versionLabel = new Label
            {
                Text = "Version " + Setup.Version,
                Font = new Font("Segoe UI", 9f),
                ForeColor = _pal.TextSecondary,
                AutoSize = true,
                Location = new Point(24, 22)
            };
            footerBar.Controls.Add(versionLabel);
            _btnPrimary = new FluentButton { Palette = _pal, Primary = true, Text = "Install", Location = new Point(ClientSize.Width - 24 - 128, 16) };
            _btnSecondary = new FluentButton { Palette = _pal, Primary = false, Text = "Cancel", Location = new Point(ClientSize.Width - 24 - 128 - 136, 16) };
            footerBar.Controls.Add(_btnPrimary);
            footerBar.Controls.Add(_btnSecondary);
            Controls.Add(footerBar);
            // Keep footer buttons anchored on the right when the DPI-scaled size differs.
            _btnPrimary.Anchor = AnchorStyles.Top | AnchorStyles.Right;
            _btnSecondary.Anchor = AnchorStyles.Top | AnchorStyles.Right;
            footerBar.Resize += delegate
            {
                _btnPrimary.Left = footerBar.ClientSize.Width - 24 - _btnPrimary.Width;
                _btnSecondary.Left = _btnPrimary.Left - 8 - _btnSecondary.Width;
            };

            BuildOptionsPanel();
            BuildProgressPanel();
            BuildDonePanel();
            BuildErrorPanel();
            ShowPage(_optionsPanel);

            _worker = new BackgroundWorker();
            _worker.WorkerReportsProgress = true;
            _worker.DoWork += WorkerDoWork;
            _worker.ProgressChanged += WorkerProgressChanged;
            _worker.RunWorkerCompleted += WorkerCompleted;

            _marqueeTimer = new Timer { Interval = 30 };
            _marqueeTimer.Tick += delegate { if (_bar != null && _bar.MarqueeMode) { _bar.AdvanceMarquee(); } };
            _marqueeTimer.Start();
        }

        private Label MakeLabel(string text, float size, bool bold, Color color)
        {
            return new Label
            {
                Text = text,
                Font = new Font("Segoe UI", size, bold ? FontStyle.Bold : FontStyle.Regular),
                ForeColor = color,
                AutoSize = true
            };
        }

        private void BuildOptionsPanel()
        {
            _optionsPanel = new Panel { Dock = DockStyle.Fill, BackColor = _pal.AppBg, Padding = new Padding(32, 24, 32, 12) };
            int x = 32;

            Label heading = MakeLabel("Install Blitz NoAds", 14f, true, _pal.Text);
            heading.Location = new Point(x, 24);
            _optionsPanel.Controls.Add(heading);

            Label desc = MakeLabel(
                "Blitz NoAds blocks the Blitz.gg desktop client's in-app advertising stack. " +
                "It is scoped to Blitz only — no system-wide DNS or hosts changes are needed for the default mode. " +
                "Admin rights are requested once by the installer itself.",
                10f, false, _pal.TextSecondary);
            desc.Location = new Point(x, 58);
            desc.Size = new Size(ClientSize.Width - 64, 48);
            _optionsPanel.Controls.Add(desc);

            Label will = MakeLabel("This setup will:", 10.5f, true, _pal.Text);
            will.Location = new Point(x, 118);
            _optionsPanel.Controls.Add(will);

            string[] bullets = new string[]
            {
                "Install the app to " + _installDir,
                "Generate the Blitz-scoped PAC (ad requests fail fast, the rest of Windows is untouched)",
                "Route your existing Blitz shortcuts and autostart through the launcher",
                "Protect launches after Blitz updates, so ads stay blocked (recommended)"
            };
            int by = 148;
            foreach (string b in bullets)
            {
                Label row = MakeLabel("✓  " + b, 10f, false, _pal.Text);
                row.Location = new Point(x + 8, by);
                _optionsPanel.Controls.Add(row);
                by += 26;
            }

            _chkDesktop = new FluentCheckBox { Palette = _pal, Text = "Create desktop shortcut \"Blitz (no ads)\"", Location = new Point(x, by + 14), Width = 560, Checked = true };
            _optionsPanel.Controls.Add(_chkDesktop);
            _chkIfeo = new FluentCheckBox { Palette = _pal, Text = "Keep ad blocking after Blitz updates (recommended)", Location = new Point(x, by + 46), Width = 560, Checked = true };
            _optionsPanel.Controls.Add(_chkIfeo);
            _chkLaunch = new FluentCheckBox { Palette = _pal, Text = "Launch Blitz after setup", Location = new Point(x, by + 78), Width = 560, Checked = true };
            _optionsPanel.Controls.Add(_chkLaunch);

            _btnPrimary.Click += delegate { StartInstall(); };
            _btnSecondary.Click += delegate { Close(); };
            Controls.Add(_optionsPanel);
        }

        private void BuildProgressPanel()
        {
            _progressPanel = new Panel { Dock = DockStyle.Fill, BackColor = _pal.AppBg, Padding = new Padding(32, 24, 32, 12) };
            int x = 32;
            Label heading = MakeLabel("Installing…", 14f, true, _pal.Text);
            heading.Location = new Point(x, 24);
            _progressPanel.Controls.Add(heading);

            _statusLabel = MakeLabel("Preparing…", 10f, false, _pal.TextSecondary);
            _statusLabel.Location = new Point(x, 62);
            _statusLabel.Size = new Size(ClientSize.Width - 64, 24);
            _progressPanel.Controls.Add(_statusLabel);

            _bar = new FluentProgressBar { Palette = _pal, Location = new Point(x, 100), Width = ClientSize.Width - 64 };
            _bar.Anchor = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
            _progressPanel.Controls.Add(_bar);

            _logBox = new TextBox
            {
                Multiline = true,
                ReadOnly = true,
                ScrollBars = ScrollBars.Vertical,
                BorderStyle = BorderStyle.None,
                BackColor = _pal.Surface,
                ForeColor = _pal.TextSecondary,
                Font = new Font("Consolas", 8.5f),
                Location = new Point(x, 130),
                Size = new Size(ClientSize.Width - 64, 240)
            };
            _logBox.Anchor = AnchorStyles.Top | AnchorStyles.Bottom | AnchorStyles.Left | AnchorStyles.Right;
            _progressPanel.Controls.Add(_logBox);
            Controls.Add(_progressPanel);
        }

        private void BuildDonePanel()
        {
            _donePanel = new Panel { Dock = DockStyle.Fill, BackColor = _pal.AppBg, Padding = new Padding(32, 24, 32, 12) };
            CheckCircle circle = new CheckCircle { Location = new Point(32, 36), Size = new Size(56, 56) };
            _donePanel.Controls.Add(circle);
            Label heading = MakeLabel("You're all set", 16f, true, _pal.Text);
            heading.Location = new Point(108, 44);
            _donePanel.Controls.Add(heading);
            Label body = MakeLabel(
                "Blitz NoAds was installed to:\r\n" + _installDir + "\r\n\r\n" +
                "Launch Blitz through the \"Blitz (no ads)\" shortcut or any of your existing Blitz icons — they now start with ad blocking applied, including after Blitz updates.",
                10f, false, _pal.TextSecondary);
            body.Location = new Point(32, 118);
            body.Size = new Size(ClientSize.Width - 64, 110);
            _donePanel.Controls.Add(body);
            Controls.Add(_donePanel);
        }

        private void BuildErrorPanel()
        {
            _errorPanel = new Panel { Dock = DockStyle.Fill, BackColor = _pal.AppBg, Padding = new Padding(32, 24, 32, 12) };
            Label icon = MakeLabel("✕", 28f, true, _pal.Danger);
            icon.Location = new Point(36, 30);
            _errorPanel.Controls.Add(icon);
            Label heading = MakeLabel("Installation failed", 16f, true, _pal.Text);
            heading.Location = new Point(96, 44);
            _errorPanel.Controls.Add(heading);
            _errorLabel = MakeLabel("", 10f, false, _pal.TextSecondary);
            _errorLabel.Location = new Point(32, 118);
            _errorLabel.Size = new Size(ClientSize.Width - 64, 160);
            _errorPanel.Controls.Add(_errorLabel);
            Controls.Add(_errorPanel);
        }

        private void ShowPage(Panel panel)
        {
            _optionsPanel.Visible = panel == _optionsPanel;
            _progressPanel.Visible = panel == _progressPanel;
            _donePanel.Visible = panel == _donePanel;
            _errorPanel.Visible = panel == _errorPanel;
            if (panel == _progressPanel)
            {
                _btnPrimary.Visible = false;
                _btnSecondary.Visible = false;
                ControlBox = false;
            }
            else
            {
                _btnPrimary.Visible = true;
                _btnSecondary.Visible = panel == _optionsPanel;
                _btnSecondary.Enabled = true;
                ControlBox = true;
            }
        }

        private void StartInstall()
        {
            _skipShortcutArg = _chkDesktop.Checked ? "" : "-SkipDesktopShortcut";
            _skipIfeo = !_chkIfeo.Checked;
            _btnPrimary.Enabled = false;
            ShowPage(_progressPanel);
            _worker.RunWorkerAsync();
        }

        private void WorkerDoWork(object sender, DoWorkEventArgs e)
        {
            BackgroundWorker worker = (BackgroundWorker)sender;
            string installDir = Setup.GetInstallDir();
            Stream payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("PayloadZip");
            if (payload == null) { throw new InvalidOperationException("Embedded payload missing (PayloadZip)."); }
            using (payload)
            {
                worker.ReportProgress(0, "Extracting files…");
                Setup.ExtractPayload(payload, installDir, delegate(int pct)
                {
                    worker.ReportProgress(pct * 35 / 100, "Extracting files… " + pct + "%");
                });

                string buildDir = Path.Combine(installDir, "build");
                Directory.CreateDirectory(buildDir);
                _installScript = Path.Combine(Path.Combine(installDir, "scripts"), "install.ps1");
                if (!File.Exists(_installScript))
                {
                    throw new FileNotFoundException("install.ps1 missing after extraction.", _installScript);
                }

                worker.ReportProgress(35, "Generating PAC and patching shortcuts…");
                bool skipDesktop = !string.IsNullOrEmpty(_skipShortcutArg);
                int exitCode = Setup.RunInstaller(installDir, _installScript, _logPath, skipDesktop, _skipIfeo, delegate(string line)
                {
                    worker.ReportProgress(-1, "LOG:" + line);
                    string trimmed = line.Trim();
                    if (trimmed.Length > 110) { trimmed = trimmed.Substring(0, 107) + "..."; }
                    worker.ReportProgress(-2, trimmed);
                });
                e.Result = exitCode;
            }
        }

        private void WorkerProgressChanged(object sender, ProgressChangedEventArgs e)
        {
            string state = e.UserState as string;
            if (state == null) { return; }
            if (state.StartsWith("LOG:", StringComparison.Ordinal))
            {
                _logBox.AppendText(state.Substring(4) + "\r\n");
            }
            else if (e.ProgressPercentage >= 0)
            {
                _bar.MarqueeMode = false;
                _bar.Value = Math.Max(_bar.Minimum, Math.Min(_bar.Maximum, e.ProgressPercentage));
                _statusLabel.Text = state;
            }
            else
            {
                _bar.MarqueeMode = true;
                if (!string.IsNullOrWhiteSpace(state)) { _statusLabel.Text = state; }
            }
        }

        private void WorkerCompleted(object sender, RunWorkerCompletedEventArgs e)
        {
            _bar.MarqueeMode = false;
            ControlBox = true;
            _btnPrimary.Enabled = true;
            if (e.Error != null)
            {
                ShowError("Something went wrong while installing:\r\n" + e.Error.Message + "\r\n\r\nSee log:\r\n" + _logPath);
                return;
            }
            int exitCode = e.Result is int ? (int)e.Result : 1;
            if (exitCode != 0)
            {
                ShowError("The installer script reported an error (exit code " + exitCode + ").\r\n\r\nSee log:\r\n" + _logPath);
                return;
            }
            _bar.Value = 100;
            _btnPrimary.Text = _chkLaunch.Checked ? "Launch Blitz" : "Finish";
            _btnPrimary.Click -= PrimaryDoneClick;
            _btnPrimary.Click += PrimaryDoneClick;
            ShowPage(_donePanel);
            ExitCode = 0;
        }

        private void PrimaryDoneClick(object sender, EventArgs e)
        {
            if (_chkLaunch.Checked)
            {
                try { Setup.LaunchBlitz(_installScript); }
                catch { }
            }
            Close();
        }

        private void ShowError(string message)
        {
            _errorLabel.Text = message;
            _btnPrimary.Text = "Close";
            _btnPrimary.Click -= PrimaryDoneClick;
            _btnPrimary.Click += delegate { Close(); };
            ExitCode = 1;
            ShowPage(_errorPanel);
        }
    }
}
