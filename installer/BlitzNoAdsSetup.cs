// Self-elevating bootstrapper for Blitz NoAds.
//
// Built with the classic .NET Framework csc.exe, so this file sticks to C# 5
// syntax (no string interpolation, pattern matching or out variables).
//
// The app payload is embedded as the managed resource "PayloadZip". On a normal
// run the zip is extracted to %LOCALAPPDATA%\BlitzNoAds\app and the bundled
// scripts\install.ps1 is executed. --dry-run only prints what would happen; it
// extracts nothing and runs nothing, so smoke tests can use a manifest-free
// build without triggering a UAC prompt.
using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Text;
using System.Windows.Forms;

namespace BlitzNoAds
{
    internal static class Setup
    {
        [STAThread]
        public static int Main(string[] args)
        {
            bool dryRun = false;
            bool silent = false;
            for (int i = 0; i < args.Length; i++)
            {
                if (string.Equals(args[i], "--dry-run", StringComparison.OrdinalIgnoreCase))
                {
                    dryRun = true;
                }
                else if (string.Equals(args[i], "--silent", StringComparison.OrdinalIgnoreCase))
                {
                    silent = true;
                }
            }

            try
            {
                return Run(dryRun, silent);
            }
            catch (Exception ex)
            {
                if (dryRun || silent)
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

        private static int Run(bool dryRun, bool silent)
        {
            string installDir = Path.Combine(
                Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "BlitzNoAds"),
                "app");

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
                    if (!dryRunReport(payload))
                    {
                        return 1;
                    }
                    return 0;
                }

                ExtractPayload(payload, installDir);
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

                int exitCode = RunInstaller(installDir, installScript, logPath, !createDesktopShortcut);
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
                    try
                    {
                        LaunchBlitz(installScript);
                    }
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
            try
            {
                answer = Console.ReadLine();
            }
            catch (IOException)
            {
                // No usable console (for example a detached launch): use the default.
                return true;
            }
            if (string.IsNullOrWhiteSpace(answer))
            {
                return true;
            }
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
                    if (string.IsNullOrEmpty(entry.FullName))
                    {
                        continue;
                    }
                    Console.WriteLine("  " + entry.FullName);
                    shown++;
                    if (shown >= 5)
                    {
                        break;
                    }
                }
            }
            return true;
        }

        private static void ExtractPayload(Stream payload, string installDir)
        {
            string root = Path.GetFullPath(installDir);
            if (!root.EndsWith(Path.DirectorySeparatorChar.ToString(), StringComparison.Ordinal))
            {
                root += Path.DirectorySeparatorChar;
            }
            Directory.CreateDirectory(installDir);

            using (ZipArchive archive = new ZipArchive(payload, ZipArchiveMode.Read))
            {
                foreach (ZipArchiveEntry entry in archive.Entries)
                {
                    // Compress-Archive stores directory entries with a trailing slash.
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
                    if (!string.IsNullOrEmpty(parent))
                    {
                        Directory.CreateDirectory(parent);
                    }
                    if (File.Exists(fullPath))
                    {
                        File.Delete(fullPath);
                    }
                    entry.ExtractToFile(fullPath, true);
                }
            }
        }

        private static int RunInstaller(string installDir, string installScript, string logPath, bool skipDesktopShortcut)
        {
            string powershell = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.System),
                "WindowsPowerShell\\v1.0\\powershell.exe");
            if (!File.Exists(powershell))
            {
                powershell = "powershell.exe";
            }

            ProcessStartInfo info = new ProcessStartInfo();
            info.FileName = powershell;
            info.Arguments = "-NoProfile -ExecutionPolicy Bypass -File \"" + installScript + "\"";
            if (skipDesktopShortcut)
            {
                info.Arguments += " -SkipDesktopShortcut";
            }
            info.WorkingDirectory = installDir;
            info.UseShellExecute = false;
            info.RedirectStandardOutput = true;
            info.RedirectStandardError = true;
            info.CreateNoWindow = false;

            using (StreamWriter log = new StreamWriter(logPath, false, new UTF8Encoding(false)))
            {
                log.AutoFlush = true;
                log.WriteLine("[setup] running " + installScript);
                object gate = new object();
                DataReceivedEventHandler handler = delegate(object sender, DataReceivedEventArgs e)
                {
                    if (e.Data == null)
                    {
                        return;
                    }
                    lock (gate)
                    {
                        // Console writes keep the visible progress window useful even
                        // though stdout is redirected; the same lines go to the log.
                        Console.WriteLine(e.Data);
                        log.WriteLine(e.Data);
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
                // Second wait drains the asynchronous output handlers.
                process.WaitForExit();
                int exitCode = process.ExitCode;
                lock (gate)
                {
                    log.WriteLine("[setup] install.ps1 exit code " + exitCode);
                }
                process.Dispose();
                return exitCode;
            }
        }

        private static void LaunchBlitz(string installScript)
        {
            string launcher = Path.Combine(Path.GetDirectoryName(installScript), "launch_noads.ps1");
            if (!File.Exists(launcher))
            {
                throw new FileNotFoundException("launcher missing after install.", launcher);
            }

            string powershell = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.System),
                "WindowsPowerShell\\v1.0\\powershell.exe");
            if (!File.Exists(powershell))
            {
                powershell = "powershell.exe";
            }

            ProcessStartInfo info = new ProcessStartInfo();
            info.FileName = powershell;
            info.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File \"" + launcher + "\"";
            info.UseShellExecute = true;
            // ShellExecute honours SW_HIDE for the initial window; the launcher's
            // own -WindowStyle Hidden keeps its child console out of sight.
            info.WindowStyle = ProcessWindowStyle.Hidden;
            Process.Start(info);
        }
    }
}
