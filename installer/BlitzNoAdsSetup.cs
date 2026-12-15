// Self-elevating bootstrapper for Blitz NoAds.
//
// Built with the classic .NET Framework csc.exe, so this file sticks to C# 5
// syntax (no string interpolation, pattern matching or out variables).
//
// The app payload is embedded as the managed resource "PayloadZip". On a normal
// interactive run a Fluent 2-styled GUI (owner-drawn WinForms) collects options
// and drives the same backend (extract payload, run scripts\install.ps1).
// --silent, --dry-run and --no-gui keep the original console flow for
// automation and smoke tests, so no GUI ever blocks a scripted run.
// --dry-run extracts and runs nothing.
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("Blitz NoAds Setup")]
[assembly: AssemblyCompany("BlitzNoAds")]
[assembly: AssemblyProduct("Blitz NoAds")]
[assembly: AssemblyDescription("Installer for Blitz NoAds (blocks Blitz.gg in-app ads on Windows)")]

namespace BlitzNoAds
{
    internal static class Setup
    {
        // Fallback shown in the GUI footer when the payload is unreadable.
        // scripts\build_installer.ps1 fails the build when this drifts from
        // the pyproject.toml version (the generated AssemblyInfo file cannot
        // be used here: this file declares its own assembly attributes).
        internal const string Version = "0.1.3";

        // Child process currently spawned by RunInstaller, tracked so the GUI
        // cancel path can kill it. Null outside a spawn.
        internal static Process ActiveProcess;

        // GUI worker driving the install, if any; cancellation is checked
        // immediately after the child spawn. Null in the console flow.
        internal static BackgroundWorker ActiveWorker;

        // Set at the backup-commit point in RunInstaller. Once the backup of
        // the previous tree is committed, a cancel that arrives afterwards
        // loses to the successful install instead of reporting a cancel.
        internal static bool BackupCommitted;

        private static Mutex _instanceMutex;

        internal static bool IsCancellationPending()
        {
            BackgroundWorker worker = ActiveWorker;
            return worker != null && worker.CancellationPending;
        }

        internal static void ThrowIfCancelled()
        {
            if (BackupCommitted) { return; }
            if (IsCancellationPending())
            {
                throw new OperationCanceledException("cancelled");
            }
        }

        // Cross-process guard shared with Clean (same mutex name): only one
        // installer at a time may mutate shortcuts/registry/app tree. An
        // abandoned mutex (previous owner died) counts as acquired.
        internal static bool TryAcquireSingleInstance()
        {
            try
            {
                _instanceMutex = new Mutex(false, @"Global\BlitzNoAds.Installer");
            }
            catch (UnauthorizedAccessException)
            {
                try { _instanceMutex = new Mutex(false, @"BlitzNoAds.Installer"); }
                catch { _instanceMutex = null; return true; }
            }
            catch { _instanceMutex = null; return true; }
            try
            {
                return _instanceMutex.WaitOne(TimeSpan.Zero, false);
            }
            catch (AbandonedMutexException)
            {
                return true;
            }
            catch
            {
                return true;
            }
        }

        internal static void KillProcessTree(Process process)
        {
            if (process == null) { return; }
            try
            {
                if (!process.HasExited)
                {
                    try
                    {
                        ProcessStartInfo killInfo = new ProcessStartInfo();
                        killInfo.FileName = "taskkill.exe";
                        killInfo.Arguments = "/T /F /PID " + process.Id;
                        killInfo.UseShellExecute = false;
                        killInfo.CreateNoWindow = true;
                        using (Process killer = Process.Start(killInfo))
                        {
                            if (killer != null) { killer.WaitForExit(3000); }
                        }
                    }
                    catch { }
                    try { if (!process.HasExited) { process.Kill(); } }
                    catch { }
                }
            }
            catch { }
        }

        // Best-effort UAC profile check: the elevated token's profile folder
        // leaf vs the interactive desktop (explorer.exe) owner leaf. Returns a
        // warning only when both are known and differ; any failure is silent.
        internal static string GetProfileMismatchWarning()
        {
            try
            {
                string profile = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
                if (string.IsNullOrWhiteSpace(profile)) { return null; }
                string profileLeaf = Path.GetFileName(profile.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar));
                string ownerLeaf = GetExplorerOwnerLeaf();
                if (string.IsNullOrWhiteSpace(profileLeaf) || string.IsNullOrWhiteSpace(ownerLeaf)) { return null; }
                if (string.Equals(profileLeaf, ownerLeaf, StringComparison.OrdinalIgnoreCase)) { return null; }
                return "WARNING: this installer is running under a different user profile than the desktop. Shortcuts and settings may be created for the other account.";
            }
            catch { return null; }
        }

        private static string GetExplorerOwnerLeaf()
        {
            try
            {
                string powershell = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.System),
                    "WindowsPowerShell\\v1.0\\powershell.exe");
                if (!File.Exists(powershell)) { powershell = "powershell.exe"; }
                ProcessStartInfo info = new ProcessStartInfo();
                info.FileName = powershell;
                info.Arguments = "-NoProfile -NonInteractive -Command \"$p = Get-CimInstance Win32_Process -Filter \\\"Name='explorer.exe'\\\" | Select-Object -First 1; if ($p) { $o = Invoke-CimMethod -InputObject $p -MethodName GetOwner; Write-Output $o.User }\"";
                info.UseShellExecute = false;
                info.CreateNoWindow = true;
                info.RedirectStandardOutput = true;
                info.RedirectStandardError = true;
                using (Process process = Process.Start(info))
                {
                    if (process == null) { return null; }
                    // Async reads drain both pipes while the timeout below
                    // bounds the whole probe; a blocking ReadToEnd first could
                    // hang past the timeout waiting for a stuck child.
                    StringBuilder outputBuilder = new StringBuilder();
                    object outputGate = new object();
                    process.OutputDataReceived += delegate(object sender, DataReceivedEventArgs e)
                    {
                        if (e.Data == null) { return; }
                        lock (outputGate) { outputBuilder.Append(e.Data).Append('\n'); }
                    };
                    process.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs e)
                    {
                        // Drain stderr so a chatty child cannot fill the pipe.
                    };
                    process.BeginOutputReadLine();
                    process.BeginErrorReadLine();
                    if (!process.WaitForExit(3000))
                    {
                        try { process.Kill(); } catch { }
                        return null;
                    }
                    process.WaitForExit();
                    string output;
                    lock (outputGate) { output = outputBuilder.ToString(); }
                    if (string.IsNullOrWhiteSpace(output)) { return null; }
                    string owner = output.Trim().Split(new char[] { '\r', '\n' })[0].Trim();
                    int slash = owner.LastIndexOf('\\');
                    if (slash >= 0 && slash + 1 < owner.Length) { owner = owner.Substring(slash + 1); }
                    return string.IsNullOrWhiteSpace(owner) ? null : owner;
                }
            }
            catch { return null; }
        }

        internal sealed class InstallResultInfo
        {
            public bool Found;
            public string Pac;
            public string Shortcuts;
            public string Ifeo;
            public string UninstallRegistration;
            public string Retarget;
        }

        internal static InstallResultInfo ReadInstallResult(string installDir)
        {
            InstallResultInfo result = new InstallResultInfo();
            try
            {
                string path = Path.Combine(Path.Combine(installDir, "build"), "install-result.json");
                if (!File.Exists(path)) { return result; }
                string text = File.ReadAllText(path);
                result.Pac = ReadResultField(text, "pac");
                result.Shortcuts = ReadResultField(text, "shortcuts");
                result.Ifeo = ReadResultField(text, "ifeo");
                result.UninstallRegistration = ReadResultField(text, "uninstallRegistration");
                result.Retarget = ReadResultField(text, "retarget");
                result.Found = result.Pac != null || result.Shortcuts != null || result.Ifeo != null ||
                    result.UninstallRegistration != null || result.Retarget != null;
            }
            catch { }
            return result;
        }

        private static string ReadResultField(string text, string field)
        {
            try
            {
                Match match = Regex.Match(text, "\"" + field + "\"\\s*:\\s*\"([^\"]*)\"", RegexOptions.IgnoreCase);
                return match.Success ? match.Groups[1].Value : null;
            }
            catch { return null; }
        }

        // One summary line per install.ps1 step; failed/skipped steps are
        // called out as warnings so nobody overstates what succeeded.
        internal static List<string> BuildInstallResultSummaryLines(InstallResultInfo result)
        {
            List<string> lines = new List<string>();
            if (result == null || !result.Found)
            {
                lines.Add("[setup] WARNING: install step details unavailable (install-result.json missing)");
                return lines;
            }
            AddResultLine(lines, "pac", result.Pac);
            AddResultLine(lines, "shortcuts", result.Shortcuts);
            AddResultLine(lines, "retarget", result.Retarget);
            AddResultLine(lines, "uninstallRegistration", result.UninstallRegistration);
            AddResultLine(lines, "ifeo", result.Ifeo);
            return lines;
        }

        private static void AddResultLine(List<string> lines, string step, string value)
        {
            string state = string.IsNullOrWhiteSpace(value) ? "unknown" : value.Trim().ToLowerInvariant();
            if (state == "ok")
            {
                lines.Add("[setup] step " + step + ": ok");
            }
            else
            {
                lines.Add("[setup] WARNING: step " + step + ": " + state);
            }
        }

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

            if (!dryRun && !TryAcquireSingleInstance())
            {
                string message = "Another Blitz NoAds installer is already running.";
                if (!silent && !noGui && Environment.UserInteractive)
                {
                    MessageBox.Show(message, "Blitz NoAds Setup", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                }
                else
                {
                    Console.Error.WriteLine("error: " + message);
                }
                return 1;
            }

            try
            {
                if (!dryRun && !silent && !noGui && Environment.UserInteractive)
                {
                    Application.EnableVisualStyles();
                    Application.SetCompatibleTextRenderingDefault(false);
                    string guiVersion = Version;
                    Stream vp = Assembly.GetExecutingAssembly().GetManifestResourceStream("PayloadZip");
                    if (vp != null)
                    {
                        using (vp) { guiVersion = ReadPayloadVersion(vp); }
                    }
                    using (SetupForm form = new SetupForm(guiVersion))
                    {
                        Application.Run(form);
                        return form.ExitCode;
                    }
                }
                return Run(dryRun, silent, noGui);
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
            // Test/support override: full install dir, bypasses LocalApplicationData.
            string overrideDir = null;
#if BLITZ_NOADS_TEST_HOOKS
            overrideDir = Environment.GetEnvironmentVariable("BLITZ_NOADS_INSTALL_DIR");
#endif
            if (!string.IsNullOrWhiteSpace(overrideDir))
            {
                return Path.GetFullPath(overrideDir.Trim());
            }
            return Path.Combine(
                Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "BlitzNoAds"),
                "app");
        }

        private static int Run(bool dryRun, bool silent, bool noGui)
        {
            string profileWarning = GetProfileMismatchWarning();
            if (!string.IsNullOrEmpty(profileWarning))
            {
                Console.WriteLine(profileWarning);
            }
            string installDir = GetInstallDir();

            Stream payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("PayloadZip");
            if (payload == null)
            {
                throw new InvalidOperationException("Embedded payload missing (PayloadZip).");
            }

            using (payload)
            {
                string payloadVersion = ReadPayloadVersion(payload);
                if (dryRun)
                {
                    Console.WriteLine("Blitz NoAds setup (dry run)");
                    Console.WriteLine("installDir: " + installDir);
                    Console.WriteLine("payload version: " + payloadVersion);
                    if (!dryRunReport(payload)) { return 1; }
                    return 0;
                }

                // The single-instance mutex is already held, so no concurrent
                // run can own the stale siblings swept here.
                CleanupStaleBackupSiblings(installDir, null);
                string backupPath = ExtractPayload(payload, installDir, null);
                Console.WriteLine("payload extracted to " + installDir);

                string buildDir = Path.Combine(installDir, "build");
                Directory.CreateDirectory(buildDir);
                string logPath = Path.Combine(buildDir, "install.log");

                string installScript = Path.Combine(Path.Combine(installDir, "scripts"), "install.ps1");
                if (!File.Exists(installScript))
                {
                    throw new FileNotFoundException("install.ps1 missing after extraction.", installScript);
                }

                // ExtractPayload carried the previous install's prefs into the
                // new tree; they only preset the prompt default and the
                // effective IFEO decision (there is no console IFEO prompt).
                // Interactive runs pass explicit choices to install.ps1 below,
                // so these values cannot silently override a fresh answer.
                bool prefDesktopShortcut = true;
                bool prefKeepBlockingAfterUpdates = true;
                TryReadInstallerPrefs(installDir, out prefDesktopShortcut, out prefKeepBlockingAfterUpdates);
                bool createDesktopShortcut = true;
                if (!silent)
                {
                    createDesktopShortcut = PromptDesktopShortcut(prefDesktopShortcut);
                }
                bool skipIfeo = !prefKeepBlockingAfterUpdates;

                // The prompt above is an extract-to-run window: a same-user
                // process could swap scripts in it. RunInstaller re-hashes every
                // extracted script against the embedded payload manifest before
                // spawning powershell.exe, so the window no longer matters.
                ApplyTestScriptTamper(installDir);
                int exitCode = RunInstaller(installDir, installScript, logPath, !createDesktopShortcut, skipIfeo, null, silent, backupPath, !silent);
                if (exitCode != 0)
                {
                    if (!silent && !noGui)
                    {
                        MessageBox.Show(
                            "Installation failed (install.ps1 exit code " + exitCode + ").\n\nSee log:\n" + logPath,
                            "Blitz NoAds Setup",
                            MessageBoxButtons.OK,
                            MessageBoxIcon.Error);
                    }
                    return 1;
                }

                foreach (string summaryLine in BuildInstallResultSummaryLines(ReadInstallResult(installDir)))
                {
                    Console.WriteLine(summaryLine);
                }

                if (!silent)
                {
                    string prefsError;
                    WriteInstallerPrefs(installDir, createDesktopShortcut, !skipIfeo, out prefsError);
                    if (!string.IsNullOrEmpty(prefsError))
                    {
                        Console.WriteLine("[setup] WARNING: could not write installer preferences: " + prefsError);
                    }
                }

                if (silent)
                {
                    Console.WriteLine("[setup] installation complete (silent)");
                    return 0;
                }

                DialogResult answer = DialogResult.No;
                if (!noGui)
                {
                answer = MessageBox.Show(
                    "Blitz NoAds installed to:\n" + installDir + "\n\nLaunch Blitz now?",
                    "Blitz NoAds Setup",
                    MessageBoxButtons.YesNo,
                    MessageBoxIcon.Information);
                }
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

        private static bool PromptDesktopShortcut(bool defaultCreateDesktopShortcut)
        {
            Console.Write(defaultCreateDesktopShortcut
                ? "Create desktop shortcut? [Y/n]: "
                : "Create desktop shortcut? [y/N]: ");
            string answer;
            try { answer = Console.ReadLine(); }
            catch (IOException) { return defaultCreateDesktopShortcut; }
            if (string.IsNullOrWhiteSpace(answer)) { return defaultCreateDesktopShortcut; }
            answer = answer.Trim().ToLowerInvariant();
            return !(answer == "n" || answer == "no");
        }

        // Test-only hook: simulates an attacker swapping an extracted script in
        // the window between extraction and the elevated spawn. The body only
        // compiles into test-hook builds.
        private static void ApplyTestScriptTamper(string installDir)
        {
#if BLITZ_NOADS_TEST_HOOKS
            string relative = Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_TAMPER_SCRIPT");
            if (string.IsNullOrWhiteSpace(relative)) { return; }
            string path = Path.Combine(installDir, relative.Trim());
            if (!File.Exists(path))
            {
                throw new FileNotFoundException("test tamper target missing.", path);
            }
            StringBuilder extra = new StringBuilder();
            extra.Append("\r\n# tampered\r\n");
            string marker = Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_TAMPER_MARKER");
            if (!string.IsNullOrWhiteSpace(marker))
            {
                extra.Append("New-Item -ItemType File -Force -Path '")
                    .Append(marker.Trim().Replace("'", "''"))
                    .Append("' | Out-Null\r\n");
            }
            File.AppendAllText(path, extra.ToString(), new UTF8Encoding(false));
#endif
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
                int verified = VerifyPayloadHashes(archive);
                Console.WriteLine("payload integrity: OK (" + verified + " files)");
            }
            return true;
        }

        private static string NormalizeEntryPath(string path)
        {
            if (path == null) { return string.Empty; }
            string unified = path.Replace('/', '\\').TrimStart('\\');
            List<string> parts = new List<string>();
            foreach (string part in unified.Split('\\'))
            {
                if (part.Length == 0 || part == ".") { continue; }
                if (part == "..")
                {
                    if (parts.Count > 0 && parts[parts.Count - 1] != "..")
                    {
                        parts.RemoveAt(parts.Count - 1);
                    }
                    else
                    {
                        parts.Add(part);
                    }
                    continue;
                }
                parts.Add(part);
            }
            return string.Join("\\", parts.ToArray());
        }

        private static string ComputeStreamSha256Hex(Stream stream)
        {
            using (SHA256 sha256 = SHA256.Create())
            {
                byte[] hashBytes = sha256.ComputeHash(stream);
                StringBuilder builder = new StringBuilder(hashBytes.Length * 2);
                foreach (byte b in hashBytes)
                {
                    builder.Append(b.ToString("x2"));
                }
                return builder.ToString();
            }
        }

        internal static int VerifyPayloadHashes(ZipArchive archive)
        {
            Dictionary<string, ZipArchiveEntry> entriesByPath;
            Dictionary<string, string> expectedByPath = ReadPayloadManifest(archive, out entriesByPath);

            foreach (string present in entriesByPath.Keys)
            {
                if (!string.Equals(present, "SHA256SUMS.txt", StringComparison.OrdinalIgnoreCase) &&
                    !expectedByPath.ContainsKey(present))
                {
                    throw new InvalidDataException("payload integrity check failed (unlisted entry): " + present);
                }
            }

            int verified = 0;
            foreach (KeyValuePair<string, string> pair in expectedByPath)
            {
                ZipArchiveEntry entry;
                if (!entriesByPath.TryGetValue(pair.Key, out entry))
                {
                    throw new InvalidDataException("payload integrity check failed: " + pair.Key);
                }
                string actualHash;
                using (Stream entryStream = entry.Open())
                {
                    actualHash = ComputeStreamSha256Hex(entryStream);
                }
                if (!string.Equals(actualHash, pair.Value, StringComparison.OrdinalIgnoreCase))
                {
                    throw new InvalidDataException("payload integrity check failed: " + pair.Key);
                }
                verified++;
            }
            return verified;
        }

        private static Dictionary<string, string> ReadPayloadManifest(
            ZipArchive archive, out Dictionary<string, ZipArchiveEntry> entriesByPath)
        {
            ZipArchiveEntry manifestEntry = null;
            entriesByPath = new Dictionary<string, ZipArchiveEntry>(StringComparer.OrdinalIgnoreCase);
            foreach (ZipArchiveEntry entry in archive.Entries)
            {
                string normalized = NormalizeEntryPath(entry.FullName);
                if (normalized.Length == 0) { continue; }
                entriesByPath[normalized] = entry;
                if (string.Equals(normalized, "SHA256SUMS.txt", StringComparison.OrdinalIgnoreCase))
                {
                    manifestEntry = entry;
                }
            }
            if (manifestEntry == null)
            {
                throw new InvalidDataException("payload integrity manifest missing (SHA256SUMS.txt); refusing unverified payload");
            }

            Dictionary<string, string> expectedByPath = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            using (Stream manifestStream = manifestEntry.Open())
            using (StreamReader reader = new StreamReader(manifestStream))
            {
                string line;
                while ((line = reader.ReadLine()) != null)
                {
                    if (string.IsNullOrWhiteSpace(line)) { continue; }
                    if (line.Length < 66) { continue; }
                    string expectedHash = line.Substring(0, 64);
                    string listedPath = NormalizeEntryPath(line.Substring(66).Trim());
                    if (listedPath.Length == 0) { continue; }
                    expectedByPath[listedPath] = expectedHash;
                }
            }
            return expectedByPath;
        }

        // Recomputed at spawn time: the extracted scripts sit in a user-writable
        // directory, so Setup verifies them against the payload manifest right
        // before every elevated powershell.exe script spawn.
        internal static void VerifyExtractedScripts(string installDir)
        {
            Stream payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("PayloadZip");
            if (payload == null)
            {
                throw new InvalidDataException("embedded payload missing; cannot verify the extracted scripts");
            }
            using (payload)
            using (ZipArchive archive = new ZipArchive(payload, ZipArchiveMode.Read))
            {
                Dictionary<string, ZipArchiveEntry> entriesByPath;
                Dictionary<string, string> expectedByPath = ReadPayloadManifest(archive, out entriesByPath);
                int verified = 0;
                foreach (KeyValuePair<string, string> pair in expectedByPath)
                {
                    if (!pair.Key.StartsWith("scripts\\", StringComparison.OrdinalIgnoreCase))
                    {
                        continue;
                    }
                    string fullPath = Path.Combine(installDir, pair.Key);
                    if (!File.Exists(fullPath))
                    {
                        throw new InvalidDataException(
                            "extracted script missing: " + pair.Key + "; refusing to run the install scripts");
                    }
                    string actualHash;
                    using (FileStream stream = new FileStream(fullPath, FileMode.Open, FileAccess.Read, FileShare.Read))
                    {
                        actualHash = ComputeStreamSha256Hex(stream);
                    }
                    if (!string.Equals(actualHash, pair.Value, StringComparison.OrdinalIgnoreCase))
                    {
                        throw new InvalidDataException(
                            "extracted script integrity check failed: " + pair.Key +
                            " (payload hash mismatch); refusing to run the install scripts");
                    }
                    verified++;
                }
                if (verified == 0)
                {
                    throw new InvalidDataException(
                        "payload manifest lists no scripts; refusing to run the install scripts");
                }
            }
        }

        internal static string ReadPayloadVersion(Stream payload)
        {
            try
            {
                payload.Seek(0, SeekOrigin.Begin);
                using (ZipArchive archive = new ZipArchive(payload, ZipArchiveMode.Read, true))
                {
                    foreach (ZipArchiveEntry entry in archive.Entries)
                    {
                        string name = entry.FullName.Replace('/', '\\');
                        if (string.Equals(name, "version.txt", StringComparison.OrdinalIgnoreCase))
                        {
                            using (StreamReader reader = new StreamReader(entry.Open()))
                            {
                                string line = reader.ReadLine();
                                if (!string.IsNullOrWhiteSpace(line))
                                {
                                    string v = line.Trim();
                                    bool ok = v.Length > 0;
                                    foreach (char c in v)
                                    {
                                        if (!(char.IsDigit(c) || c == '.' || c == '-' || char.IsLetter(c))) { ok = false; break; }
                                    }
                                    if (ok)
                                    {
                                        payload.Seek(0, SeekOrigin.Begin);
                                        return v;
                                    }
                                }
                            }
                        }
                    }
                }
            }
            catch { }
            try { payload.Seek(0, SeekOrigin.Begin); } catch { }
            return Version;
        }

        // Returns the backup path of the replaced previous tree (null on a
        // fresh install). The caller owns the backup: it is deleted only after
        // the installer script succeeds, and restored on failure.
        internal static string ExtractPayload(Stream payload, string installDir, Action<int> progress)
        {
            string root = Path.GetFullPath(installDir);
            string parentDir = Path.GetDirectoryName(root);
            if (!string.IsNullOrEmpty(parentDir)) { Directory.CreateDirectory(parentDir); }
            string staging = Path.Combine(parentDir, ".blitznoads-staging-" + Guid.NewGuid().ToString("N").Substring(0, 8));
            string backup = Path.Combine(parentDir, ".blitznoads-backup-" + Guid.NewGuid().ToString("N").Substring(0, 8));
            Directory.CreateDirectory(staging);
            string stagingRoot = Path.GetFullPath(staging);
            if (!stagingRoot.EndsWith(Path.DirectorySeparatorChar.ToString(), StringComparison.Ordinal))
            {
                stagingRoot += Path.DirectorySeparatorChar;
            }

            bool swapped = false;
            string backupResult = null;
            try
            {
                using (ZipArchive archive = new ZipArchive(payload, ZipArchiveMode.Read))
                {
                    VerifyPayloadHashes(archive);
                    int total = archive.Entries.Count;
                    int done = 0;
                    foreach (ZipArchiveEntry entry in archive.Entries)
                    {
                        if (entry.FullName.EndsWith("/", StringComparison.Ordinal) ||
                            entry.FullName.EndsWith("\\", StringComparison.Ordinal))
                        {
                            continue;
                        }

                        if (string.Equals(NormalizeEntryPath(entry.FullName), "SHA256SUMS.txt", StringComparison.OrdinalIgnoreCase))
                        {
                            continue;
                        }

                        string relative = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                        string fullPath = Path.GetFullPath(Path.Combine(staging, relative));
                        if (!fullPath.StartsWith(stagingRoot, StringComparison.OrdinalIgnoreCase))
                        {
                            throw new InvalidDataException("Unsafe zip entry escapes the install directory: " + entry.FullName);
                        }

                        string entryParent = Path.GetDirectoryName(fullPath);
                        if (!string.IsNullOrEmpty(entryParent)) { Directory.CreateDirectory(entryParent); }
                        entry.ExtractToFile(fullPath, true);
                        done++;
                        if (progress != null && total > 0) { progress(done * 100 / total); }
                    }
                }

                bool hadExisting = Directory.Exists(installDir);
                if (hadExisting)
                {
                    string oldPrefs = Path.Combine(installDir, ".installer-prefs.json");
                    if (File.Exists(oldPrefs))
                    {
                        File.Copy(oldPrefs, Path.Combine(staging, ".installer-prefs.json"), true);
                    }
                    // Parity with prefs: the wiring state records the original
                    // shortcut/Run targets and must survive an upgrade, or a
                    // later uninstall can no longer restore them. Copied
                    // unconditionally when present; install.ps1 validates it
                    // downstream and aborts on a corrupt file.
                    string oldWiringState = Path.Combine(
                        Path.Combine(installDir, "build"), "wiring-state.json");
                    if (File.Exists(oldWiringState))
                    {
                        string stagingBuild = Path.Combine(staging, "build");
                        Directory.CreateDirectory(stagingBuild);
                        File.Copy(oldWiringState, Path.Combine(stagingBuild, "wiring-state.json"), true);
                    }
                    Directory.Move(installDir, backup);
                    backupResult = backup;
                }
                try
                {
                    Directory.Move(staging, installDir);
                    swapped = true;
                }
                catch
                {
                    if (hadExisting && Directory.Exists(backup) && !Directory.Exists(installDir))
                    {
                        try { Directory.Move(backup, installDir); } catch { }
                    }
                    throw;
                }
                // The backup is deliberately kept here: RunInstaller deletes
                // it only after install.ps1 succeeds and restores it on
                // failure, so a failed upgrade never loses the working tree.
            }
            finally
            {
                if (!swapped && Directory.Exists(staging))
                {
                    try { Directory.Delete(staging, true); } catch { }
                }
            }
            return backupResult;
        }

        internal static void CommitExtractedPayload(string backupPath, Action<string> onLine)
        {
            if (string.IsNullOrEmpty(backupPath)) { return; }
            try
            {
                if (Directory.Exists(backupPath))
                {
                    Directory.Delete(backupPath, true);
                }
            }
            catch (Exception ex)
            {
                string message = "[setup] WARNING: could not delete backup of previous install: " + ex.Message;
                Console.WriteLine(message);
                if (onLine != null) { try { onLine(message); } catch { } }
            }
        }

        internal static void RollbackExtractedPayload(string installDir, string backupPath, Action<string> onLine)
        {
            if (string.IsNullOrEmpty(backupPath) || !Directory.Exists(backupPath))
            {
                return;
            }
            string message = "[setup] WARNING: install failed; restoring previous install from backup: " + backupPath;
            Console.WriteLine(message);
            if (onLine != null) { try { onLine(message); } catch { } }
            try
            {
                if (Directory.Exists(installDir))
                {
                    Directory.Delete(installDir, true);
                }
                Directory.Move(backupPath, installDir);
                string restored = "[setup] previous install restored: " + installDir;
                Console.WriteLine(restored);
                if (onLine != null) { try { onLine(restored); } catch { } }
            }
            catch (Exception ex)
            {
                string failed = "[setup] WARNING: rollback failed: " + ex.Message + " (backup kept at " + backupPath + ")";
                Console.WriteLine(failed);
                if (onLine != null) { try { onLine(failed); } catch { } }
            }
        }

        // Best-effort sweep of leftover staging/backup siblings from earlier
        // runs. Callers hold the single-instance mutex and call before
        // extracting, so every matching sibling is stale by construction.
        internal static void CleanupStaleBackupSiblings(string installDir, Action<string> onLine)
        {
            try
            {
                string parentDir = Path.GetDirectoryName(Path.GetFullPath(installDir));
                if (string.IsNullOrEmpty(parentDir) || !Directory.Exists(parentDir)) { return; }
                foreach (string dir in Directory.GetDirectories(parentDir))
                {
                    string name = Path.GetFileName(dir);
                    bool stale = name.StartsWith(".blitznoads-backup-", StringComparison.OrdinalIgnoreCase) ||
                        name.StartsWith(".blitznoads-staging-", StringComparison.OrdinalIgnoreCase);
                    if (!stale) { continue; }
                    try
                    {
                        Directory.Delete(dir, true);
                        string message = "[setup] removed stale installer temp dir: " + dir;
                        Console.WriteLine(message);
                        if (onLine != null) { try { onLine(message); } catch { } }
                    }
                    catch (Exception ex)
                    {
                        string message = "[setup] WARNING: could not remove stale installer temp dir " + dir + ": " + ex.Message;
                        Console.WriteLine(message);
                        if (onLine != null) { try { onLine(message); } catch { } }
                    }
                }
            }
            catch (Exception ex)
            {
                string message = "[setup] WARNING: stale installer temp dir sweep failed: " + ex.Message;
                Console.WriteLine(message);
                if (onLine != null) { try { onLine(message); } catch { } }
            }
        }

        // Reads .installer-prefs.json from an existing install. Absent or
        // unreadable prefs yield the defaults (both choices on) and false.
        internal static bool TryReadInstallerPrefs(string installDir, out bool desktopShortcut, out bool keepBlockingAfterUpdates)
        {
            desktopShortcut = true;
            keepBlockingAfterUpdates = true;
            try
            {
                string path = Path.Combine(installDir, ".installer-prefs.json");
                if (!File.Exists(path)) { return false; }
                string text = File.ReadAllText(path);
                desktopShortcut = ReadPrefsBool(text, "desktopShortcut", true);
                keepBlockingAfterUpdates = ReadPrefsBool(text, "keepBlockingAfterUpdates", true);
                return true;
            }
            catch
            {
                desktopShortcut = true;
                keepBlockingAfterUpdates = true;
                return false;
            }
        }

        private static bool ReadPrefsBool(string text, string field, bool defaultValue)
        {
            try
            {
                Match match = Regex.Match(
                    text, "\"" + field + "\"\\s*:\\s*(true|false)", RegexOptions.IgnoreCase);
                if (!match.Success) { return defaultValue; }
                return string.Equals(match.Groups[1].Value, "true", StringComparison.OrdinalIgnoreCase);
            }
            catch { return defaultValue; }
        }

        internal static bool WriteInstallerPrefs(string installDir, bool desktopShortcut, bool keepBlockingAfterUpdates, out string error)
        {
            error = null;
            try
            {
                string path = Path.Combine(installDir, ".installer-prefs.json");
                string json = "{\"desktopShortcut\":" + (desktopShortcut ? "true" : "false") +
                    ",\"keepBlockingAfterUpdates\":" + (keepBlockingAfterUpdates ? "true" : "false") + "}";
                File.WriteAllText(path, json, new UTF8Encoding(false));
                return true;
            }
            catch (Exception ex)
            {
                error = ex.Message;
                Console.WriteLine("[setup] WARNING: could not write installer preferences: " + ex.Message);
                return false;
            }
        }

        // explicitChoices is true only for interactive (non-silent) runs: the
        // explicit -SkipXxx:$false negatives then stop stale prefs copied from
        // the previous install overriding the current choices. Silent updater
        // runs pass false and install.ps1 applies the saved prefs itself.
        internal static int RunInstaller(string installDir, string installScript, string logPath, bool skipDesktopShortcut, bool skipIfeo, Action<string> onLine, bool nonInteractive, string backupPath, bool explicitChoices)
        {
            BackupCommitted = false;
            try
            {
            VerifyExtractedScripts(installDir);

            string powershell = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.System),
                "WindowsPowerShell\\v1.0\\powershell.exe");
            if (!File.Exists(powershell)) { powershell = "powershell.exe"; }

            ProcessStartInfo info = new ProcessStartInfo();
            info.FileName = powershell;
            info.Arguments = "-NoProfile -ExecutionPolicy RemoteSigned";
            if (nonInteractive) { info.Arguments += " -NonInteractive"; }
            info.Arguments += " -File \"" + installScript + "\"";
            // Explicit negative without a switch-false value: PowerShell 5.1
            // cannot bind -SkipDesktopShortcut:$false from a native command
            // line (the value arrives as a string and binding fails), so
            // interactive runs pass the positive enable switches instead.
            if (skipDesktopShortcut) { info.Arguments += " -SkipDesktopShortcut"; }
            else if (explicitChoices) { info.Arguments += " -EnableDesktopShortcut"; }
            if (skipIfeo) { info.Arguments += " -SkipIfeo"; }
            else if (explicitChoices) { info.Arguments += " -EnableIfeo"; }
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
                ActiveProcess = process;
                // Re-check right after the spawn assignment: a cancel that
                // raced the start must kill the child it just missed, instead
                // of being noticed only after the install already ran.
                try
                {
                    ThrowIfCancelled();
                }
                catch (OperationCanceledException)
                {
                    KillProcessTree(process);
                    throw;
                }
                process.BeginOutputReadLine();
                process.BeginErrorReadLine();
                int exitCode;
                try
                {
                    // Poll in slices so a GUI cancel can kill the child; the
                    // second parameterless wait flushes async output handlers.
                    while (!process.WaitForExit(500))
                    {
                    }
                    process.WaitForExit();
                    exitCode = process.ExitCode;
                }
                finally
                {
                    if (object.ReferenceEquals(ActiveProcess, process))
                    {
                        ActiveProcess = null;
                    }
                }
                lock (gate) { log.WriteLine("[setup] install.ps1 exit code " + exitCode); }
                process.Dispose();
                if (exitCode == 0)
                {
                    CommitExtractedPayload(backupPath, onLine);
                    BackupCommitted = true;
                }
                else
                {
                    RollbackExtractedPayload(installDir, backupPath, onLine);
                }
                return exitCode;
            }
            }
            catch
            {
                RollbackExtractedPayload(installDir, backupPath, onLine);
                throw;
            }
        }

        internal static void LaunchBlitz(string installScript)
        {
            string launcher = Path.Combine(Path.GetDirectoryName(installScript), "launch_noads.ps1");
            if (!File.Exists(launcher))
            {
                throw new FileNotFoundException("launcher missing after install.", launcher);
            }
            string installDir = Path.GetDirectoryName(Path.GetDirectoryName(installScript));
            if (!string.IsNullOrEmpty(installDir))
            {
                VerifyExtractedScripts(installDir);
            }

            string powershell = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.System),
                "WindowsPowerShell\\v1.0\\powershell.exe");
            if (!File.Exists(powershell)) { powershell = "powershell.exe"; }

            ProcessStartInfo info = new ProcessStartInfo();
            info.FileName = powershell;
            info.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File \"" + launcher + "\"";
            info.UseShellExecute = true;
            info.WindowStyle = ProcessWindowStyle.Hidden;
            Process.Start(info);
        }
    }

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

    internal sealed class SetupForm : Form
    {
        private readonly FluentPalette _pal;
        private readonly string _installDir;
        private readonly string _logPath;
        private readonly string _displayVersion;
        private readonly BackgroundWorker _worker;
        private Panel _optionsPanel;
        private Panel _progressPanel;
        private Panel _donePanel;
        private Panel _errorPanel;
        private Label _statusLabel;
        private Label _errorLabel;
        private TextBox _logBox;
        private FluentProgressBar _bar;
        private FluentButton _btnInstall;
        private FluentButton _btnCancel;
        private FluentButton _btnDone;
        private FluentButton _btnError;
        private FluentButton _btnProgressCancel;
        private Label _doneHeading;
        private Setup.InstallResultInfo _installResult;
        private FluentCheckBox _chkDesktop;
        private FluentCheckBox _chkIfeo;
        private FluentCheckBox _chkLaunch;
        private System.Windows.Forms.Timer _marqueeTimer;
        private System.Windows.Forms.Timer _fadeTimer;
        private System.Windows.Forms.Timer _timeoutTimer;
        private string _installScript;
        private bool _skipIfeo;
        private bool _completed;
        private bool _cancelTimedOut;
        private bool _closeWhenCancelled;
        private Label _doneBody;
        private string _doneBaseText;

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            // Closing mid-install: ask first, then cancel + kill the child and
            // defer the close until the worker reports cancelled.
            if (_worker != null && _worker.IsBusy)
            {
                DialogResult answer = MessageBox.Show(
                    "Installation is still running. Cancel it?",
                    "Blitz NoAds Setup",
                    MessageBoxButtons.YesNo,
                    MessageBoxIcon.Question);
                if (answer != DialogResult.Yes)
                {
                    e.Cancel = true;
                    return;
                }
                ExitCode = 1;
                _closeWhenCancelled = true;
                e.Cancel = true;
                RequestWorkerCancel();
                return;
            }
            // Abandoning before completion (options page, or mid-progress
            // without a completed result) is a nonzero exit.
            if (!_completed && ExitCode == 0)
            {
                ExitCode = 1;
            }
            base.OnFormClosing(e);
        }

        private void RequestWorkerCancel()
        {
            try { _worker.CancelAsync(); }
            catch { }
            Setup.KillProcessTree(Setup.ActiveProcess);
            if (_statusLabel != null) { _statusLabel.Text = "Cancelling..."; }
        }

        private void RequestCancelWithConfirm()
        {
            if (_worker == null || !_worker.IsBusy) { return; }
            DialogResult answer = MessageBox.Show(
                "Cancel installation?",
                "Blitz NoAds Setup",
                MessageBoxButtons.YesNo,
                MessageBoxIcon.Question);
            if (answer != DialogResult.Yes) { return; }
            ExitCode = 1;
            RequestWorkerCancel();
        }

        public int ExitCode { get; private set; }

        public SetupForm(string displayVersion = null)
        {
            _displayVersion = string.IsNullOrWhiteSpace(displayVersion) ? Setup.Version : displayVersion.Trim();
            _pal = FluentPalette.SystemPrefersDark() ? FluentPalette.Dark() : FluentPalette.Light();
            _installDir = Setup.GetInstallDir();
            _logPath = Path.Combine(Path.Combine(_installDir, "build"), "install.log");

            Text = "Blitz NoAds Setup";
            ClientSize = new Size(920, 600);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            MinimizeBox = false;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = _pal.AppBg;
            Font = new Font("Segoe UI", 10f);
            KeyPreview = true;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); }
            catch { }

            BuildBrandRail();
            Panel rightHost = new Panel { Location = new Point(300, 0), Size = new Size(620, 600), Anchor = AnchorStyles.Top | AnchorStyles.Bottom | AnchorStyles.Left | AnchorStyles.Right, BackColor = _pal.AppBg };
            Controls.Add(rightHost);
            BuildOptionsPanel(rightHost);
            BuildProgressPanel(rightHost);
            BuildDonePanel(rightHost);
            BuildErrorPanel(rightHost);
            ShowPage(_optionsPanel, false);

            _worker = new BackgroundWorker();
            _worker.WorkerReportsProgress = true;
            _worker.WorkerSupportsCancellation = true;
            _worker.DoWork += WorkerDoWork;
            _worker.ProgressChanged += WorkerProgressChanged;
            _worker.RunWorkerCompleted += WorkerCompleted;

            _marqueeTimer = new System.Windows.Forms.Timer { Interval = 30 };
            _marqueeTimer.Tick += delegate { if (_bar != null && _bar.MarqueeMode) { _bar.AdvanceMarquee(); } };

            _fadeTimer = new System.Windows.Forms.Timer { Interval = 16 };
            _fadeTimer.Tick += delegate
            {
                if (Opacity < 1.0)
                {
                    Opacity = Math.Min(1.0, Opacity + 0.09);
                }
                else
                {
                    _fadeTimer.Stop();
                }
            };

            _btnInstall.Click += PrimaryOptionsClick;
            _btnCancel.Click += delegate { ExitCode = 1; Close(); };

            _timeoutTimer = new System.Windows.Forms.Timer { Interval = 600000 };
            _timeoutTimer.Tick += delegate
            {
                _timeoutTimer.Stop();
                _cancelTimedOut = true;
                if (_worker != null && _worker.IsBusy)
                {
                    ExitCode = 1;
                    RequestWorkerCancel();
                }
            };
        }

        protected override void OnShown(EventArgs e)
        {
            base.OnShown(e);
            try { _btnInstall.Focus(); }
            catch { }
        }

        protected override void OnKeyDown(KeyEventArgs e)
        {
            if (e.KeyCode == Keys.Escape && _optionsPanel.Visible)
            {
                ExitCode = 1;
                Close();
            }
            else if (e.KeyCode == Keys.Escape && _progressPanel.Visible)
            {
                RequestCancelWithConfirm();
            }
            base.OnKeyDown(e);
        }

        private void BuildBrandRail()
        {
            GradientPanel rail = new GradientPanel { Dock = DockStyle.Left, Width = 300 };
            PictureBox logo = new PictureBox { Location = new Point(80, 64), Size = new Size(140, 140), SizeMode = PictureBoxSizeMode.Zoom };
            try
            {
                Stream logoStream = Assembly.GetExecutingAssembly().GetManifestResourceStream("BlitzLogoPng");
                if (logoStream != null) { using (logoStream) { logo.Image = new Bitmap(logoStream); } }
            }
            catch { }
            rail.Controls.Add(logo);

            Label brand = MakeLabel("Blitz NoAds", 19f, true, Color.White);
            brand.Location = new Point(20, 224);
            brand.Size = new Size(260, 34);
            brand.TextAlign = ContentAlignment.MiddleCenter;
            brand.BackColor = Color.Transparent; rail.Controls.Add(brand);

            Label tagline = MakeLabel("Block Blitz.gg in-app ads.\r\nScoped to Blitz only.", 10.5f, false, Color.FromArgb(185, 192, 232));
            tagline.Location = new Point(20, 262);
            tagline.Size = new Size(260, 48);
            tagline.TextAlign = ContentAlignment.TopCenter;
            tagline.BackColor = Color.Transparent; rail.Controls.Add(tagline);

            Label version = MakeLabel("Version " + _displayVersion, 9f, false, Color.FromArgb(140, 150, 190));
            version.Location = new Point(20, 552);
            version.Size = new Size(260, 24);
            version.TextAlign = ContentAlignment.MiddleCenter;
            version.BackColor = Color.Transparent; rail.Controls.Add(version);

            Controls.Add(rail);
        }

        private Label MakeLabel(string text, float size, bool bold, Color color)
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

        private CardPanel MakeOptionCard(Panel parent, int y, FluentCheckBox check, string description)
        {
            CardPanel card = new CardPanel { Palette = _pal, Location = new Point(36, y), Size = new Size(548, 68) };
            check.Location = new Point(16, 10);
            check.Size = new Size(card.Width - 32, 28);
            card.Controls.Add(check);
            Label desc = MakeLabel(description, 9.5f, false, _pal.TextSecondary);
            desc.BackColor = _pal.Surface;
            desc.Location = new Point(48, 40);
            desc.Size = new Size(card.Width - 64, 20);
            card.Controls.Add(desc);
            parent.Controls.Add(card);
            return card;
        }

        private void BuildOptionsPanel(Panel host)
        {
            _optionsPanel = new Panel { Dock = DockStyle.Fill, BackColor = _pal.AppBg };
            int x = 36;

            Label heading = MakeLabel("Install Blitz NoAds", 20f, true, _pal.Text);
            heading.Location = new Point(x, 30);
            _optionsPanel.Controls.Add(heading);

            Label desc = MakeLabel(
                "Blitz NoAds blocks the Blitz.gg client's in-app advertising stack. " +
                "Admin rights are requested once by the installer itself; nothing else needs your attention.",
                10.5f, false, _pal.TextSecondary);
            desc.Location = new Point(x, 70);
            desc.AutoSize = false; desc.Size = new Size(548, 44);
            _optionsPanel.Controls.Add(desc);

            Label optionsCaption = MakeLabel("Options", 11f, true, _pal.Text);
            optionsCaption.Location = new Point(x, 128);
            _optionsPanel.Controls.Add(optionsCaption);

            bool desktopShortcut = true;
            bool keepBlockingAfterUpdates = true;
            try
            {
                Setup.TryReadInstallerPrefs(_installDir, out desktopShortcut, out keepBlockingAfterUpdates);
            }
            catch { }
            _chkDesktop = new FluentCheckBox { Palette = _pal, Text = "Create desktop shortcut", Checked = desktopShortcut };
            _chkDesktop.AccessibleName = "Create desktop shortcut Blitz (no ads)";
            MakeOptionCard(_optionsPanel, 154, _chkDesktop, "Adds a \"Blitz (no ads)\" shortcut to your desktop.");

            _chkIfeo = new FluentCheckBox { Palette = _pal, Text = "Keep blocking after Blitz updates", Checked = keepBlockingAfterUpdates };
            _chkIfeo.AccessibleName = "Keep ad blocking after Blitz updates";
            MakeOptionCard(_optionsPanel, 234, _chkIfeo, "Blitz relaunches after its own updates would otherwise skip the blocker.");

            _chkLaunch = new FluentCheckBox { Palette = _pal, Text = "Launch Blitz after setup", Checked = true };
            MakeOptionCard(_optionsPanel, 314, _chkLaunch, "Open Blitz with ad blocking applied when setup finishes.");

            Label locCaption = MakeLabel("Installs to", 11f, true, _pal.Text);
            locCaption.Location = new Point(x, 408);
            _optionsPanel.Controls.Add(locCaption);

            CardPanel locCard = new CardPanel { Palette = _pal, Location = new Point(x, 434), Size = new Size(548, 44) };
            Label locText = MakeLabel(_installDir, 10f, false, _pal.Text);
            locText.Font = new Font("Consolas", 9.5f);
            locText.Location = new Point(16, 12);
            locCard.Controls.Add(locText);
            _optionsPanel.Controls.Add(locCard);

            string profileWarning = Setup.GetProfileMismatchWarning();
            if (!string.IsNullOrEmpty(profileWarning))
            {
                Label warning = MakeLabel(profileWarning, 9.5f, true, _pal.Danger);
                warning.Location = new Point(x, 482);
                warning.AutoSize = false; warning.Size = new Size(548, 26);
                _optionsPanel.Controls.Add(warning);
            }

            _btnInstall = new FluentButton { Palette = _pal, Primary = true, Text = "&Install", Location = new Point(452, 512) };
            _optionsPanel.Controls.Add(_btnInstall);
            _btnCancel = new FluentButton { Palette = _pal, Primary = false, Text = "&Cancel", Location = new Point(312, 512) };
            _optionsPanel.Controls.Add(_btnCancel);

            host.Controls.Add(_optionsPanel);
        }

        private void BuildProgressPanel(Panel host)
        {
            _progressPanel = new Panel { Dock = DockStyle.Fill, BackColor = _pal.AppBg };
            int x = 36;
            Label heading = MakeLabel("Installing…", 20f, true, _pal.Text);
            heading.Location = new Point(x, 30);
            _progressPanel.Controls.Add(heading);

            _statusLabel = MakeLabel("Preparing…", 10.5f, false, _pal.TextSecondary);
            _statusLabel.AccessibleName = "Installation status";
            _statusLabel.Location = new Point(x, 74);
            _statusLabel.AutoSize = false; _statusLabel.Size = new Size(548, 26);
            _progressPanel.Controls.Add(_statusLabel);

            _bar = new FluentProgressBar { Palette = _pal, Location = new Point(x, 112), Width = 548 };
            _bar.AccessibleName = "Installation progress";
            _progressPanel.Controls.Add(_bar);

            CardPanel logCard = new CardPanel { Palette = _pal, Location = new Point(x, 140), Size = new Size(548, 330) };
            _logBox = new TextBox
            {
                Multiline = true,
                ReadOnly = true,
                ScrollBars = ScrollBars.Vertical,
                BorderStyle = BorderStyle.None,
                BackColor = _pal.Surface,
                ForeColor = _pal.TextSecondary,
                Font = new Font("Consolas", 9f),
                Location = new Point(12, 12),
                Size = new Size(logCard.Width - 24, logCard.Height - 24),
                AccessibleName = "Installation log"
            };
            logCard.Controls.Add(_logBox);
            _progressPanel.Controls.Add(logCard);

            _btnProgressCancel = new FluentButton { Palette = _pal, Primary = false, Text = "&Cancel", Location = new Point(452, 512) };
            _btnProgressCancel.AccessibleName = "Cancel installation";
            _btnProgressCancel.Click += delegate { RequestCancelWithConfirm(); };
            _progressPanel.Controls.Add(_btnProgressCancel);
            host.Controls.Add(_progressPanel);
        }

        private void BuildDonePanel(Panel host)
        {
            _donePanel = new Panel { Dock = DockStyle.Fill, BackColor = _pal.AppBg };
            int x = 36;
            StatusCircle circle = new StatusCircle { Palette = _pal, Location = new Point(x, 40), Size = new Size(64, 64) };
            _donePanel.Controls.Add(circle);
            Label heading = MakeLabel("You're all set", 20f, true, _pal.Text);
            heading.Location = new Point(x + 84, 52);
            _doneHeading = heading;
            _donePanel.Controls.Add(heading);
            Label body = MakeLabel(
                "Blitz NoAds was installed. Launch Blitz through the \"Blitz (no ads)\" shortcut or any of your existing Blitz icons.\r\n\r\n" +
                _installDir,
                10.5f, false, _pal.TextSecondary);
            body.Location = new Point(x, 128);
            body.AutoSize = false; body.Size = new Size(548, 120);
            _doneBody = body;
            _doneBaseText = body.Text;
            _donePanel.Controls.Add(body);

            _btnDone = new FluentButton { Palette = _pal, Primary = true, Text = "&Finish", Location = new Point(452, 512) };
            _btnDone.Click += PrimaryDoneClick;
            _donePanel.Controls.Add(_btnDone);
            host.Controls.Add(_donePanel);
        }

        private void BuildErrorPanel(Panel host)
        {
            _errorPanel = new Panel { Dock = DockStyle.Fill, BackColor = _pal.AppBg };
            int x = 36;
            StatusCircle circle = new StatusCircle { Palette = _pal, IsError = true, Location = new Point(x, 40), Size = new Size(64, 64) };
            _errorPanel.Controls.Add(circle);
            Label heading = MakeLabel("Installation failed", 20f, true, _pal.Text);
            heading.Location = new Point(x + 84, 52);
            _errorPanel.Controls.Add(heading);
            _errorLabel = MakeLabel("", 10.5f, false, _pal.TextSecondary);
            _errorLabel.Location = new Point(x, 128);
            _errorLabel.AutoSize = false; _errorLabel.Size = new Size(548, 170);
            _errorPanel.Controls.Add(_errorLabel);

            _btnError = new FluentButton { Palette = _pal, Primary = true, Text = "&Close", Location = new Point(452, 512) };
            _btnError.Click += delegate { Close(); };
            _errorPanel.Controls.Add(_btnError);
            host.Controls.Add(_errorPanel);
        }

        private void ShowPage(Panel panel, bool fade)
        {
            _optionsPanel.Visible = panel == _optionsPanel;
            _progressPanel.Visible = panel == _progressPanel;
            _donePanel.Visible = panel == _donePanel;
            _errorPanel.Visible = panel == _errorPanel;
            if (panel == _progressPanel) { ControlBox = false; }
            if (panel == _optionsPanel)
            {
                AcceptButton = _btnInstall;
                CancelButton = _btnCancel;
            }
            else if (panel == _progressPanel)
            {
                AcceptButton = null;
                CancelButton = _btnProgressCancel;
            }
            else if (panel == _donePanel)
            {
                AcceptButton = _btnDone;
                CancelButton = null;
            }
            else if (panel == _errorPanel)
            {
                AcceptButton = _btnError;
                CancelButton = null;
            }
            if (fade)
            {
                Opacity = 0.55;
                _fadeTimer.Start();
            }
        }

        private void PrimaryOptionsClick(object sender, EventArgs e)
        {
            StartInstall();
        }

        private void StartInstall()
        {
            _cancelTimedOut = false;
            _skipIfeo = !_chkIfeo.Checked;
            bool skipDesktop = !_chkDesktop.Checked;
            _skipDesktopFlag = skipDesktop;
            ShowPage(_progressPanel, true);
            ControlBox = false;
            _marqueeTimer.Start();
            _timeoutTimer.Start();
            _worker.RunWorkerAsync();
        }

        private bool _skipDesktopFlag;

        private void WorkerDoWork(object sender, DoWorkEventArgs e)
        {
            BackgroundWorker worker = (BackgroundWorker)sender;
            Setup.ActiveWorker = worker;
            try
            {
            string installDir = Setup.GetInstallDir();
            Setup.CleanupStaleBackupSiblings(installDir, delegate(string line) { worker.ReportProgress(-1, "LOG:" + line); });
            Stream payload = Assembly.GetExecutingAssembly().GetManifestResourceStream("PayloadZip");
            if (payload == null) { throw new InvalidOperationException("Embedded payload missing (PayloadZip)."); }
            using (payload)
            {
                worker.ReportProgress(0, "Extracting files…");
                string backupPath = Setup.ExtractPayload(payload, installDir, delegate(int pct)
                {
                    worker.ReportProgress(pct * 35 / 100, "Extracting files… " + pct + "%");
                });
                if (worker.CancellationPending)
                {
                    Setup.RollbackExtractedPayload(installDir, backupPath, null);
                    e.Cancel = true;
                    return;
                }

                string buildDir = Path.Combine(installDir, "build");
                Directory.CreateDirectory(buildDir);
                _installScript = Path.Combine(Path.Combine(installDir, "scripts"), "install.ps1");
                if (!File.Exists(_installScript))
                {
                    throw new FileNotFoundException("install.ps1 missing after extraction.", _installScript);
                }

                worker.ReportProgress(35, "Generating PAC and patching shortcuts…");
                int exitCode = Setup.RunInstaller(installDir, _installScript, _logPath, _skipDesktopFlag, _skipIfeo, delegate(string line)
                {
                    worker.ReportProgress(-1, "LOG:" + line);
                    string trimmed = line.Trim();
                    if (trimmed.Length > 110) { trimmed = trimmed.Substring(0, 107) + "..."; }
                    worker.ReportProgress(-2, trimmed);
                }, true, backupPath, true);
                // Success commit wins: a cancel arriving after the backup was
                // committed (child already exited 0) is not a cancellation.
                if (worker.CancellationPending && !Setup.BackupCommitted)
                {
                    e.Cancel = true;
                    return;
                }
                e.Result = exitCode;
            }
            }
            catch (OperationCanceledException)
            {
                e.Cancel = true;
            }
            finally
            {
                Setup.ActiveWorker = null;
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
            _marqueeTimer.Stop();
            _timeoutTimer.Stop();
            _bar.MarqueeMode = false;
            ControlBox = true;
            if (e.Cancelled)
            {
                ExitCode = 1;
                if (_closeWhenCancelled)
                {
                    Close();
                    return;
                }
                ShowError((_cancelTimedOut
                    ? "Installation timed out after 10 minutes and was cancelled."
                    : "Installation cancelled.") +
                    "\r\n\r\nBlitz NoAds may be only partly installed. Run Setup again, or see the log:\r\n" + _logPath);
                return;
            }
            if (e.Error != null)
            {
                ShowError("Something went wrong while installing:\r\n\r\n" + e.Error.Message + "\r\n\r\nSee log:\r\n" + _logPath);
                return;
            }
            int exitCode = e.Result is int ? (int)e.Result : 1;
            if (exitCode != 0)
            {
                ShowError("The installer script reported an error (exit code " + exitCode + ").\r\n\r\nSee log:\r\n" + _logPath);
                return;
            }
            _bar.Value = 100;
            _installResult = Setup.ReadInstallResult(_installDir);
            string prefsError;
            bool prefsOk = Setup.WriteInstallerPrefs(_installDir, _chkDesktop.Checked, !_skipIfeo, out prefsError);
            _completed = true;
            if (_doneBody != null)
            {
                StringBuilder text = new StringBuilder(_doneBaseText);
                List<string> warnings = new List<string>();
                bool ifeoOk = !_skipIfeo && _installResult != null && _installResult.Found &&
                    string.Equals(_installResult.Ifeo, "ok", StringComparison.OrdinalIgnoreCase);
                if (ifeoOk)
                {
                    text.Append("\r\n\r\nUpdate protection is enabled, including after Blitz updates.");
                }
                else
                {
                    text.Append("\r\n\r\nNote: update protection (IFEO) is not enabled, so after a Blitz update ads may appear until you relaunch Blitz through the shortcut.");
                }
                if (_installResult == null || !_installResult.Found)
                {
                    warnings.Add("install step details unavailable (install-result.json missing)");
                }
                else
                {
                    AddDoneWarning(warnings, "pac", _installResult.Pac);
                    AddDoneWarning(warnings, "shortcuts", _installResult.Shortcuts);
                    AddDoneWarning(warnings, "retarget", _installResult.Retarget);
                    AddDoneWarning(warnings, "uninstallRegistration", _installResult.UninstallRegistration);
                    AddDoneWarning(warnings, "ifeo", _installResult.Ifeo);
                }
                if (!prefsOk)
                {
                    string prefsLine = "[setup] WARNING: could not write installer preferences: " + prefsError;
                    try { _logBox.AppendText(prefsLine + "\r\n"); } catch { }
                    warnings.Add("installer preferences could not be saved");
                }
                if (warnings.Count > 0)
                {
                    text.Append("\r\n\r\nInstalled with warnings:\r\n");
                    for (int i = 0; i < warnings.Count; i++)
                    {
                        text.Append("- ").Append(warnings[i]).Append("\r\n");
                    }
                    if (_doneHeading != null) { _doneHeading.Text = "Installed with warnings"; }
                }
                else if (_doneHeading != null)
                {
                    _doneHeading.Text = "You're all set";
                }
                _doneBody.Text = text.ToString();
            }
            _btnDone.Text = _chkLaunch.Checked ? "&Launch Blitz" : "&Finish";
            ExitCode = 0;
            ShowPage(_donePanel, true);
            _btnDone.Focus();
        }

        private static void AddDoneWarning(List<string> warnings, string step, string value)
        {
            string state = string.IsNullOrWhiteSpace(value) ? "unknown" : value.Trim().ToLowerInvariant();
            if (state != "ok")
            {
                warnings.Add(step + " step: " + state);
            }
        }

        private void PrimaryDoneClick(object sender, EventArgs e)
        {
            if (_chkLaunch.Checked)
            {
                try { Setup.LaunchBlitz(_installScript); }
                catch (Exception ex)
                {
                    MessageBox.Show(
                        "Installation finished, but Blitz could not be launched:\n\n" + ex.Message,
                        "Blitz NoAds Setup",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Warning);
                }
            }
            Close();
        }

        private void ShowError(string message)
        {
            _errorLabel.Text = message;
            ExitCode = 1;
            ShowPage(_errorPanel, true);
            _btnError.Focus();
        }
    }
}
