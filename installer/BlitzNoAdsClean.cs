// Blitz NoAds Clean - removes the Blitz NoAds install, wiring and shortcuts.
//
// Built with the classic .NET Framework csc.exe, so this file sticks to C# 5
// syntax (no string interpolation, pattern matching or out variables).
//
// Blitz itself is left installed: only the extra BlitzNoAds app tree, the
// launcher shortcuts, the IFEO debugger values and the BlitzReal.exe hardlinks
// are removed. A normal interactive double-click gets a Fluent 2-styled GUI
// (owner-drawn WinForms, same visual language as Setup). --no-gui keeps the
// console flow with its prompts; --dry-run prints the plan and changes
// nothing. --silent skips every prompt (used by the auto-updater) and never
// wipes caches unless BLITZ_NOADS_CACHE_WIPE=1.
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

namespace BlitzNoAds
{
    // Everything Clean touches, resolved once from the environment so both the
    // console flow and the GUI run the exact same target set.
    internal sealed class CleanTargets
    {
        public string AppDir;
        public string RootDir;
        public string ScriptsDir;
        public string UninstallScript;
        public string BlitzProgramsDir;
        public string BlitzDirSource;
        public string HardlinkReal;
        public string HardlinkWer;
        public string StartMenuDir;
        public string CacheRoot;
        public string[] CacheDirs;
    }

    internal static class Clean
    {
        internal const string IfeoParent =
            @"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options";
        internal const string IfeoWowParent =
            @"SOFTWARE\Wow6432Node\Microsoft\Windows NT\CurrentVersion\Image File Execution Options";
        internal const string UninstallKeyPath =
            @"Software\Microsoft\Windows\CurrentVersion\Uninstall";
        internal const string UninstallKeyName = "BlitzNoAds";

        private static readonly string[] StartMenuNames = new string[]
        {
            "Blitz (no ads).lnk",
            "Uninstall BlitzNoAds.lnk",
            "BlitzNoAds Diagnose.lnk"
        };

        // Log sink shared by the background helpers (ReportOk/Warn/Fail). The
        // console flow leaves the default; the GUI swaps in a delegate that
        // marshals each line to the log textbox.
        internal static Action<string> LogSink = delegate(string line) { Console.WriteLine(line); };

        // Optional per-phase progress sink for the GUI progress bar. The console
        // flow leaves it null.
        internal static Action<int, string> ProgressSink;

        // Child process currently spawned by RunUninstall, tracked so the GUI
        // cancel path can kill it. Null outside a spawn.
        internal static Process ActiveProcess;

        // GUI worker driving ExecuteCleanup, if any; cancellation is checked
        // between phases. Null in the console flow.
        internal static BackgroundWorker ActiveWorker;

        // Set once uninstall.ps1 has completed successfully. From that point
        // a late cancel loses to the completed uninstall instead of turning
        // a finished removal into a reported cancellation.
        internal static bool CleanupCommitted;

        private static Mutex _instanceMutex;

        // Cross-process guard shared with Setup (same mutex name): only one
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

        internal static bool IsCancellationPending()
        {
            BackgroundWorker worker = ActiveWorker;
            return worker != null && worker.CancellationPending;
        }

        internal static void ThrowIfCancelled()
        {
            if (CleanupCommitted) { return; }
            if (IsCancellationPending())
            {
                throw new OperationCanceledException("cancelled");
            }
        }

        internal static void KillActiveProcess()
        {
            Process process = ActiveProcess;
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

        [STAThread]
        public static int Main(string[] args)
        {
            bool dryRun = false;
            bool silent = false;
            bool noGui = false;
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
                else if (string.Equals(args[i], "--no-gui", StringComparison.OrdinalIgnoreCase))
                {
                    noGui = true;
                }
            }

            // Test hook: forces the console path so CI runs stay deterministic
            // (no window can appear on an interactive build agent). The env
            // read only compiles into test-hook builds.
            bool forceConsole = false;
#if BLITZ_NOADS_TEST_HOOKS
            forceConsole = string.Equals(
                (Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_FORCE_CONSOLE") ?? "").Trim(),
                "1",
                StringComparison.Ordinal);
#endif
            bool gui = !dryRun && !silent && !noGui && !forceConsole && Environment.UserInteractive;

            if (!dryRun && !TryAcquireSingleInstance())
            {
                string message = "Another Blitz NoAds installer is already running.";
                if (gui)
                {
                    MessageBox.Show(message, "Blitz NoAds Clean", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                }
                else
                {
                    Console.Error.WriteLine("error: " + message);
                }
                return 1;
            }

            try
            {
                if (gui)
                {
                    Application.EnableVisualStyles();
                    Application.SetCompatibleTextRenderingDefault(false);
                    using (CleanForm form = new CleanForm())
                    {
                        Application.Run(form);
                        return form.ExitCode;
                    }
                }
                return Run(dryRun, silent);
            }
            catch (Exception ex)
            {
                if (!gui)
                {
                    Console.Error.WriteLine("error: " + ex);
                    return 1;
                }
                MessageBox.Show(
                    "Cleanup failed.\n\n" + ex.Message,
                    "Blitz NoAds Clean",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error);
                return 1;
            }
        }

        internal static CleanTargets ComputeTargets()
        {
            string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string appData = Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);
            string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);

            string appDir = GetInstallDir();
            // Default layout is %LOCALAPPDATA%\BlitzNoAds\app, so the app tree is
            // the parent. With the test override the override itself is the
            // tree root: never delete the parent of an arbitrary path.
            string rootDir = appDir;
            bool hasInstallDirOverride = false;
#if BLITZ_NOADS_TEST_HOOKS
            hasInstallDirOverride = !string.IsNullOrWhiteSpace(
                Environment.GetEnvironmentVariable("BLITZ_NOADS_INSTALL_DIR"));
#endif
            if (!hasInstallDirOverride)
            {
                string parent = Path.GetDirectoryName(appDir.TrimEnd(Path.DirectorySeparatorChar));
                if (!string.IsNullOrEmpty(parent))
                {
                    rootDir = parent;
                }
            }
            string scriptsDir = Path.Combine(appDir, "scripts");
            string blitzDirSource;
            string blitzProgramsDir = GetBlitzInstallDir(localAppData, appDir, out blitzDirSource);
            Console.WriteLine("Blitz install dir (" + blitzDirSource + "): " + blitzProgramsDir);
            string cacheRoot = null;
#if BLITZ_NOADS_TEST_HOOKS
            cacheRoot = Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_CACHE_ROOT");
#endif
            if (string.IsNullOrWhiteSpace(cacheRoot))
            {
                cacheRoot = Path.Combine(appData, "Blitz");
            }

            CleanTargets targets = new CleanTargets();
            targets.AppDir = appDir;
            targets.RootDir = rootDir;
            targets.ScriptsDir = scriptsDir;
            targets.UninstallScript = Path.Combine(scriptsDir, "uninstall.ps1");
            targets.BlitzProgramsDir = blitzProgramsDir;
            targets.BlitzDirSource = blitzDirSource;
            targets.HardlinkReal = Path.Combine(blitzProgramsDir, "BlitzReal.exe");
            targets.HardlinkWer = Path.Combine(blitzProgramsDir, "BlitzReal_wer.dll");
            targets.StartMenuDir = GetStartMenuDir(programs);
            targets.CacheRoot = cacheRoot;
            targets.CacheDirs = new string[]
            {
                Path.Combine(cacheRoot, "Cache"),
                Path.Combine(cacheRoot, "Code Cache"),
                Path.Combine(cacheRoot, "Service Worker")
            };
            return targets;
        }

        private static int Run(bool dryRun, bool silent)
        {
            CleanTargets targets = ComputeTargets();

            Console.WriteLine("Blitz NoAds Clean" + (dryRun ? " (dry run)" : ""));
            string profileWarning = GetProfileMismatchWarning();
            if (!string.IsNullOrEmpty(profileWarning))
            {
                Console.WriteLine(profileWarning);
            }
            PrintTargets(targets);

            if (dryRun)
            {
                if (HasEmbeddedUninstallResources())
                {
                    Console.WriteLine("embedded uninstall: available");
                }
                else
                {
                    Console.WriteLine("embedded uninstall: missing (installed scripts will not be run)");
                }
                Console.WriteLine("done (dry run, nothing changed)");
                return 0;
            }

            if (!silent)
            {
                Console.Write("Type SIL to proceed: ");
                string answer = Console.ReadLine();
                if (answer == null || answer.Trim() != "SIL")
                {
                    Console.WriteLine("cancelled");
                    return 0;
                }
            }

            bool wipeCache = string.Equals(
                (Environment.GetEnvironmentVariable("BLITZ_NOADS_CACHE_WIPE") ?? "").Trim(), "1");
            if (!silent && string.IsNullOrEmpty(Environment.GetEnvironmentVariable("BLITZ_NOADS_CACHE_WIPE")))
            {
                Console.Write("Wipe Blitz cache (Cache, Code Cache, Service Worker)? [y/N]: ");
                string answer = Console.ReadLine();
                if (answer != null)
                {
                    string trimmed = answer.Trim().ToLowerInvariant();
                    wipeCache = (trimmed == "y" || trimmed == "yes");
                }
            }

            List<string> failures = ExecuteCleanup(targets, wipeCache);

            Console.WriteLine();
            if (failures.Count == 0)
            {
                Console.WriteLine("summary: 0 failure(s)");
                Console.WriteLine("done: Blitz NoAds removed. Blitz itself was left installed.");
                return 0;
            }

            Console.WriteLine("summary: " + failures.Count + " failure(s)");
            for (int i = 0; i < failures.Count; i++)
            {
                Console.WriteLine("  - " + failures[i]);
            }
            return 1;
        }

        private static void PrintTargets(CleanTargets targets)
        {
            Console.WriteLine("app dir: " + targets.AppDir);
            Console.WriteLine("uninstall script: " + targets.UninstallScript);
            Console.WriteLine("IFEO key: HKLM\\" + IfeoParent + "\\Blitz.exe");
            Console.WriteLine("  delete Debugger value only when it contains BlitzNoAds");
            Console.WriteLine("IFEO key (Wow6432Node): HKLM\\" + IfeoWowParent + "\\Blitz.exe");
            Console.WriteLine("Blitz install dir source: " + targets.BlitzDirSource);
            Console.WriteLine("hardlink: " + targets.HardlinkReal);
            Console.WriteLine("hardlink: " + targets.HardlinkWer);
            Console.WriteLine("registry key: HKCU\\" + UninstallKeyPath + "\\" + UninstallKeyName);
            Console.WriteLine("Start Menu folder: " + targets.StartMenuDir);
            Console.WriteLine("app dir tree: " + targets.RootDir);
            for (int i = 0; i < targets.CacheDirs.Length; i++)
            {
                Console.WriteLine("cache dir: " + targets.CacheDirs[i]);
            }
            string wipeEnv = Environment.GetEnvironmentVariable("BLITZ_NOADS_CACHE_WIPE");
            if (!string.IsNullOrEmpty(wipeEnv))
            {
                Console.WriteLine("BLITZ_NOADS_CACHE_WIPE=" +
                    (wipeEnv.Trim() == "1" ? "1" : "0"));
            }
        }

        // Removes everything in the target set. Shared verbatim by the console
        // flow and the GUI: same hash verification, same overrides, same
        // messages. Returns the accumulated failure list (empty on success).
        internal static List<string> ExecuteCleanup(CleanTargets targets, bool wipeCache)
        {
            List<string> failures = new List<string>();
            CleanupCommitted = false;

            // (0) Stop the background watcher/proxy first so neither can
            // restart or rewrite wiring while the tree is being removed.
            // Best-effort only: a stale or foreign pid file never fails cleanup.
            KillBackgroundProcesses(targets);

            // (1) Prefer the hash-known embedded uninstall copy. The installed
            // scripts are user-writable, so they are only executed when all
            // three files still match the embedded bytes. Otherwise the
            // embedded copies are written into the app scripts directory (never
            // %TEMP%) and run from there. Clean has no hosts-revert prompt, so
            // -RevertHosts is never passed here.
            ReportPhase(1, "Running the uninstall script...");
            string testArgs = BuildTestUninstallArgs();
            bool uninstallOk = false;
            try
            {
                bool embeddedAvailable = HasEmbeddedUninstallResources();
                if (embeddedAvailable && File.Exists(targets.UninstallScript) &&
                    InstalledScriptsMatchEmbedded(targets.ScriptsDir))
                {
                    ReportOk("using installed uninstall.ps1 (hash verified): " + targets.UninstallScript);
                    int code = RunUninstall(targets.UninstallScript, targets.ScriptsDir, testArgs);
                    if (code == 0)
                    {
                        // Commit before the cancel re-check: success wins when
                        // the cancel arrived after the uninstall completed.
                        uninstallOk = true;
                        CleanupCommitted = true;
                        ThrowIfCancelled();
                        ReportOk("uninstall.ps1 finished");
                    }
                    else
                    {
                        ReportFail("uninstall.ps1 exited with code " + code);
                        failures.Add("uninstall.ps1 exited with code " + code);
                        ThrowIfCancelled();
                    }
                }
                else if (!embeddedAvailable)
                {
                    ReportFail("embedded uninstall scripts not available; refusing to run the installed unverified copy");
                    failures.Add("embedded uninstall scripts not available; refusing to run the installed unverified copy");
                }
                else
                {
                    if (File.Exists(targets.UninstallScript))
                    {
                        ReportWarn("installed uninstall scripts failed the embedded hash check; using embedded copies");
                    }
                    Directory.CreateDirectory(targets.ScriptsDir);
                    WriteEmbeddedResource("UninstallPs1", Path.Combine(targets.ScriptsDir, "uninstall.ps1"));
                    WriteEmbeddedResource("WiringStatePs1", Path.Combine(targets.ScriptsDir, "wiring_state.ps1"));
                    WriteEmbeddedResource("HostsRevertPs1", Path.Combine(targets.ScriptsDir, "hosts_revert.ps1"));
                    // Post-write verify (TOCTOU): re-hash what landed on disk
                    // against the embedded bytes before spawning anything.
                    if (!InstalledScriptsMatchEmbedded(targets.ScriptsDir))
                    {
                        throw new InvalidDataException("embedded script verification failed after extraction; refusing to run");
                    }
                    string embeddedScript = Path.Combine(targets.ScriptsDir, "uninstall.ps1");
                    string statePath = Path.Combine(Path.Combine(targets.AppDir, "build"), "wiring-state.json");
                    ReportOk("using embedded uninstall.ps1 (extracted to app dir): " + embeddedScript);
                    string extraArgs = "-Base \"" + targets.ScriptsDir + "\" -StatePath \"" + statePath + "\"" + testArgs;
                    int code = RunUninstall(embeddedScript, targets.ScriptsDir, extraArgs);
                    if (code == 0)
                    {
                        uninstallOk = true;
                        CleanupCommitted = true;
                        ThrowIfCancelled();
                        ReportOk("embedded uninstall.ps1 finished");
                    }
                    else
                    {
                        ReportFail("embedded uninstall.ps1 exited with code " + code);
                        failures.Add("embedded uninstall.ps1 exited with code " + code);
                        ThrowIfCancelled();
                    }
                }
            }
            catch (OperationCanceledException)
            {
                throw;
            }
            catch (Exception ex)
            {
                ReportFail("uninstall.ps1: " + ex.Message);
                failures.Add("uninstall.ps1: " + ex.Message);
            }

            // (2) Remove only IFEO Debugger values that point at BlitzNoAds.
            ReportPhase(2, "Cleaning IFEO entries...");
            if (SkipIfeoCleanup())
            {
                ReportOk("IFEO cleanup skipped by test override");
            }
            else
            {
                CleanIfeo(IfeoParent + "\\Blitz.exe", failures);
                CleanIfeo(IfeoWowParent + "\\Blitz.exe", failures);
            }

            // (3) Remove the extra hardlinks; the real Blitz.exe is untouched.
            ReportPhase(3, "Removing hardlinks...");
            DeleteHardlinks(targets.HardlinkReal, targets.HardlinkWer, failures);

            // (4) Remove the HKCU uninstall registration.
            ReportPhase(4, "Removing uninstall registration...");
            RemoveUninstallKey(failures);

            // (5) Remove the Start Menu folder leftovers.
            ReportPhase(5, "Removing Start Menu shortcuts...");
            RemoveStartMenu(targets.StartMenuDir, failures);

            // (6) Remove the extracted app tree with one lock retry. Gated on
            // uninstall.ps1 success: on failure the tree (and its wiring
            // state) stays in place so the uninstall can be retried.
            ReportPhase(6, "Removing the app tree...");
            ThrowIfCancelled();
            if (uninstallOk)
            {
                DeleteTreeWithRetry(targets.RootDir, "app dir tree", failures);
            }
            else
            {
                ReportFail("uninstall.ps1 did not succeed; app tree kept for retry: " + targets.RootDir);
            }

            // (7) Optional cache wipe; only the three Blitz cache directories.
            if (wipeCache)
            {
                ReportPhase(7, "Wiping Blitz cache...");
                for (int i = 0; i < targets.CacheDirs.Length; i++)
                {
                    DeleteTreeWithRetry(targets.CacheDirs[i], "cache dir", failures);
                }
            }
            else
            {
                ReportPhase(7, "Finishing...");
                ReportOk("cache wipe not requested");
            }

            return failures;
        }

        // Kills the update watcher and the optional local proxy from their
        // pid/lock files: the watcher lock next to the app dir (new location)
        // plus the legacy lock inside build\, and the proxy pid file. Each
        // file's first integer line is the PID. Best-effort: every error is a
        // warning only and never fails the cleanup.
        internal static void KillBackgroundProcesses(CleanTargets targets)
        {
            try
            {
                string appParent = Path.GetDirectoryName(targets.AppDir.TrimEnd(
                    Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar));
                if (!string.IsNullOrEmpty(appParent))
                {
                    KillProcessFromPidFile(
                        Path.Combine(appParent, ".update-watch.lock"), "update watcher");
                }
                string buildDir = Path.Combine(targets.AppDir, "build");
                KillProcessFromPidFile(
                    Path.Combine(buildDir, ".update-watch.lock"), "update watcher");
                KillProcessFromPidFile(
                    Path.Combine(buildDir, "local-proxy.pid"), "local proxy");
            }
            catch (Exception ex)
            {
                ReportWarn("background process kill failed (continuing): " + ex.Message);
            }
        }

        private static void KillProcessFromPidFile(string path, string label)
        {
            try
            {
                if (!File.Exists(path)) { return; }
                string text = File.ReadAllText(path);
                int pid = 0;
                bool found = false;
                foreach (string line in text.Split(new char[] { '\r', '\n' }))
                {
                    int parsed;
                    if (int.TryParse(line.Trim(), out parsed))
                    {
                        pid = parsed;
                        found = true;
                        break;
                    }
                }
                if (!found || pid <= 0)
                {
                    ReportWarn("no pid found in " + label + " pid file (continuing): " + path);
                    return;
                }
                try
                {
                    using (Process process = Process.GetProcessById(pid))
                    {
                        process.Kill();
                    }
                    ReportOk("stopped " + label + " process " + pid + " (pid file " + path + ")");
                }
                catch (Exception ex)
                {
                    ReportWarn("could not stop " + label + " process " + pid + " (continuing): " + ex.Message);
                }
            }
            catch (Exception ex)
            {
                ReportWarn("could not read " + label + " pid file " + path + " (continuing): " + ex.Message);
            }
        }

        private static void ReportPhase(int phase, string label)
        {
            ThrowIfCancelled();
            Action<int, string> sink = ProgressSink;
            if (sink != null)
            {
                sink(phase * 100 / 7, label);
            }
        }

        private static void ReportOk(string message)
        {
            LogSink("[ok] " + message);
        }

        private static void ReportWarn(string message)
        {
            LogSink("[warn] " + message);
        }

        private static void ReportFail(string message)
        {
            LogSink("[fail] " + message);
        }

        private static bool HasEmbeddedUninstallResources()
        {
            string[] names = Assembly.GetExecutingAssembly().GetManifestResourceNames();
            string[] required = new string[] { "UninstallPs1", "WiringStatePs1", "HostsRevertPs1" };
            for (int i = 0; i < required.Length; i++)
            {
                bool found = false;
                for (int j = 0; j < names.Length; j++)
                {
                    if (string.Equals(names[j], required[i], StringComparison.Ordinal))
                    {
                        found = true;
                        break;
                    }
                }
                if (!found)
                {
                    return false;
                }
            }
            return true;
        }

        private static string GetInstallDir()
        {
            // Test/support override: full install dir, mirrors Setup.GetInstallDir.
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

        // Resolution order: test override (test-hook builds only), then the
        // wrapper config InstallDir recorded at install time, then registry
        // discovery of the Blitz uninstall InstallLocation, then the default.
        // The winning source is reported via `source` and logged by the caller.
        private static string GetBlitzInstallDir(string localAppData, string appDir, out string source)
        {
            source = "default";
            string overrideDir = null;
#if BLITZ_NOADS_TEST_HOOKS
            overrideDir = Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_BLITZ_INSTALL_DIR");
#endif
            if (!string.IsNullOrWhiteSpace(overrideDir))
            {
                source = "test override";
                return Path.GetFullPath(overrideDir.Trim());
            }
            try
            {
                string configPath = Path.Combine(Path.Combine(appDir, "wrapper"), "wrapper.config.json");
                if (File.Exists(configPath))
                {
                    string text = File.ReadAllText(configPath);
                    Match match = Regex.Match(text, "\"InstallDir\"\\s*:\\s*\"([^\"]*)\"");
                    if (match.Success)
                    {
                        string dir = match.Groups[1].Value.Replace(@"\\", @"\").Trim();
                        if (!string.IsNullOrWhiteSpace(dir))
                        {
                            source = "wrapper.config.json";
                            return Path.GetFullPath(dir);
                        }
                    }
                }
            }
            catch { }
            string registryDir = ResolveBlitzInstallDirFromRegistry();
            if (!string.IsNullOrWhiteSpace(registryDir))
            {
                source = "registry";
                return registryDir;
            }
            return Path.Combine(Path.Combine(localAppData, "Programs"), "Blitz");
        }

        private static string ResolveBlitzInstallDirFromRegistry()
        {
            string candidate = null;
            RegistryKey[] roots = new RegistryKey[]
            {
                Registry.CurrentUser,
                Registry.LocalMachine
            };
            string[] subPaths = new string[]
            {
                @"Software\Microsoft\Windows\CurrentVersion\Uninstall",
                @"Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Uninstall"
            };
            foreach (RegistryKey root in roots)
            {
                foreach (string subPath in subPaths)
                {
                    try
                    {
                        using (RegistryKey uninstall = root.OpenSubKey(subPath, false))
                        {
                            if (uninstall == null) { continue; }
                            foreach (string subKeyName in uninstall.GetSubKeyNames())
                            {
                                try
                                {
                                    using (RegistryKey subKey = uninstall.OpenSubKey(subKeyName, false))
                                    {
                                        if (subKey == null) { continue; }
                                        string location = subKey.GetValue("InstallLocation") as string;
                                        if (string.IsNullOrWhiteSpace(location)) { continue; }
                                        location = location.Trim().Trim('"').TrimEnd('\\');
                                        if (File.Exists(Path.Combine(location, "Blitz.exe")))
                                        {
                                            return location;
                                        }
                                        string displayName = subKey.GetValue("DisplayName") as string;
                                        if (candidate == null && displayName != null &&
                                            displayName.IndexOf("Blitz", StringComparison.OrdinalIgnoreCase) >= 0 &&
                                            location.EndsWith(@"\Blitz", StringComparison.OrdinalIgnoreCase))
                                        {
                                            candidate = location;
                                        }
                                    }
                                }
                                catch { }
                            }
                        }
                    }
                    catch { }
                }
            }
            return candidate;
        }

        private static string GetStartMenuDir(string programs)
        {
            string overrideDir = null;
#if BLITZ_NOADS_TEST_HOOKS
            overrideDir = Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_STARTMENU_DIR");
#endif
            if (!string.IsNullOrWhiteSpace(overrideDir))
            {
                return Path.GetFullPath(overrideDir.Trim());
            }
            return Path.Combine(programs, "BlitzNoAds");
        }

        private static bool SkipIfeoCleanup()
        {
#if BLITZ_NOADS_TEST_HOOKS
            string skip = Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_SKIP_IFEO");
            if (!string.IsNullOrEmpty(skip) && skip.Trim() == "1")
            {
                return true;
            }
            return !string.IsNullOrWhiteSpace(
                Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_IFEO_ROOT_PATH"));
#else
            return false;
#endif
        }

        private static string BuildTestUninstallArgs()
        {
            // Only populated by the hermetic test overrides; a normal run keeps
            // the installed/embedded defaults of uninstall.ps1. Clean always
            // passes -SkipAppTreeRemoval: Clean deletes the app tree itself,
            // synchronously and only after uninstall.ps1 succeeded, instead of
            // racing the detached deleter inside uninstall.ps1.
            StringBuilder args = new StringBuilder();
            args.Append("-SkipAppTreeRemoval");
#if BLITZ_NOADS_TEST_HOOKS
            AppendArgument(args, "-UninstallKeyPath",
                Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_UNINSTALL_KEY_PATH"));
            AppendArgument(args, "-StartMenuDir",
                Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_STARTMENU_DIR"));
            AppendArgument(args, "-BlitzInstallDir",
                Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_BLITZ_INSTALL_DIR"));
            AppendArgument(args, "-LauncherShortcutName",
                Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_LAUNCHER_NAME"));
            string ifeoRoot = Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_IFEO_ROOT_PATH");
            if (string.IsNullOrWhiteSpace(ifeoRoot) && SkipIfeoCleanup())
            {
                // A missing throwaway key keeps the spawned uninstall from
                // reading the real HKLM IFEO roots.
                ifeoRoot = @"HKCU:\Software\BlitzNoAds-Clean-Test-Ifeo";
            }
            AppendArgument(args, "-IfeoRootPath", ifeoRoot);
#endif
            return args.Length == 0 ? string.Empty : " " + args.ToString();
        }

        private static void AppendArgument(StringBuilder builder, string name, string value)
        {
            if (string.IsNullOrWhiteSpace(value))
            {
                return;
            }
            if (builder.Length > 0)
            {
                builder.Append(' ');
            }
            builder.Append(name).Append(" \"").Append(value.Trim()).Append('"');
        }

        private static bool InstalledScriptsMatchEmbedded(string scriptsDir)
        {
            string[] resources = new string[] { "UninstallPs1", "WiringStatePs1", "HostsRevertPs1" };
            string[] files = new string[] { "uninstall.ps1", "wiring_state.ps1", "hosts_revert.ps1" };
            for (int i = 0; i < resources.Length; i++)
            {
                string path = Path.Combine(scriptsDir, files[i]);
                if (!File.Exists(path))
                {
                    return false;
                }
                string embeddedHash = ComputeResourceSha256Hex(resources[i]);
                if (embeddedHash == null)
                {
                    return false;
                }
                string installedHash = ComputeFileSha256Hex(path);
                if (!string.Equals(installedHash, embeddedHash, StringComparison.OrdinalIgnoreCase))
                {
                    return false;
                }
            }
            return true;
        }

        private static string ComputeFileSha256Hex(string path)
        {
            using (FileStream stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read))
            {
                return ComputeStreamSha256Hex(stream);
            }
        }

        private static string ComputeResourceSha256Hex(string resourceName)
        {
            using (Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(resourceName))
            {
                if (stream == null)
                {
                    return null;
                }
                return ComputeStreamSha256Hex(stream);
            }
        }

        private static string ComputeStreamSha256Hex(Stream stream)
        {
            using (SHA256 sha256 = SHA256.Create())
            {
                byte[] hashBytes = sha256.ComputeHash(stream);
                StringBuilder builder = new StringBuilder(hashBytes.Length * 2);
                for (int i = 0; i < hashBytes.Length; i++)
                {
                    builder.Append(hashBytes[i].ToString("x2"));
                }
                return builder.ToString();
            }
        }

        private static void WriteEmbeddedResource(string resourceName, string targetPath)
        {
            using (Stream input = Assembly.GetExecutingAssembly().GetManifestResourceStream(resourceName))
            {
                if (input == null)
                {
                    throw new InvalidOperationException("embedded resource missing: " + resourceName);
                }
                using (FileStream output = new FileStream(targetPath, FileMode.Create, FileAccess.Write))
                {
                    input.CopyTo(output);
                }
            }
        }

        private static int RunUninstall(string scriptPath, string workingDirectory, string extraArguments)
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
            info.Arguments = "-NoProfile -ExecutionPolicy RemoteSigned -NonInteractive -File \"" + scriptPath + "\"";
            if (!string.IsNullOrEmpty(extraArguments))
            {
                info.Arguments += " " + extraArguments;
            }
            if (workingDirectory != null && Directory.Exists(workingDirectory))
            {
                info.WorkingDirectory = workingDirectory;
            }
            else
            {
                string parent = Path.GetDirectoryName(scriptPath);
                info.WorkingDirectory = string.IsNullOrEmpty(parent)
                    ? Environment.CurrentDirectory
                    : parent;
            }
            info.UseShellExecute = false;
            info.CreateNoWindow = false;

            Process process = new Process();
            process.StartInfo = info;
            process.Start();
            ActiveProcess = process;
            try
            {
                // Re-check right after the spawn assignment: a cancel that
                // raced the start kills the child it just missed. CleanupCommitted
                // is still false here, so the check always applies at spawn time.
                try
                {
                    ThrowIfCancelled();
                }
                catch (OperationCanceledException)
                {
                    KillActiveProcess();
                    throw;
                }
                // Poll in slices so a GUI cancel can kill the child; the final
                // parameterless wait flushes any async handlers.
                while (!process.WaitForExit(500))
                {
                }
                process.WaitForExit();
                return process.ExitCode;
            }
            finally
            {
                if (object.ReferenceEquals(ActiveProcess, process))
                {
                    ActiveProcess = null;
                }
                process.Dispose();
            }
        }

        private static void CleanIfeo(string keyPath, List<string> failures)
        {
            try
            {
                using (RegistryKey key = Registry.LocalMachine.OpenSubKey(keyPath, true))
                {
                    if (key == null)
                    {
                        ReportOk("IFEO key not present: HKLM\\" + keyPath);
                        return;
                    }

                    object value = key.GetValue("Debugger");
                    string debugger = value as string;
                    if (debugger == null)
                    {
                        ReportOk("IFEO key has no Debugger value: HKLM\\" + keyPath);
                    }
                    else if (debugger.IndexOf("BlitzNoAds", StringComparison.OrdinalIgnoreCase) >= 0)
                    {
                        key.DeleteValue("Debugger", false);
                        ReportOk("deleted IFEO Debugger value: HKLM\\" + keyPath);
                    }
                    else
                    {
                        ReportWarn("IFEO Debugger does not reference BlitzNoAds; left alone: HKLM\\" + keyPath);
                    }
                }

                // Remove the Blitz.exe key only when nothing else lives under it.
                int split = keyPath.LastIndexOf('\\');
                if (split < 0)
                {
                    return;
                }
                string parentPath = keyPath.Substring(0, split);
                string leaf = keyPath.Substring(split + 1);
                bool empty = false;
                using (RegistryKey parent = Registry.LocalMachine.OpenSubKey(parentPath, false))
                {
                    if (parent != null)
                    {
                        using (RegistryKey key = parent.OpenSubKey(leaf, false))
                        {
                            if (key != null && key.SubKeyCount == 0 && key.ValueCount == 0)
                            {
                                empty = true;
                            }
                        }
                        if (empty)
                        {
                            using (RegistryKey writable = Registry.LocalMachine.OpenSubKey(parentPath, true))
                            {
                                if (writable != null)
                                {
                                    writable.DeleteSubKey(leaf, false);
                                }
                            }
                            ReportOk("removed empty IFEO key: HKLM\\" + keyPath);
                        }
                    }
                }
            }
            catch (Exception ex)
            {
                ReportFail("IFEO " + keyPath + ": " + ex.Message);
                failures.Add("IFEO " + keyPath + ": " + ex.Message);
            }
        }

        private static void DeleteHardlinks(string realPath, string werPath, List<string> failures)
        {
            string[] paths = new string[] { realPath, werPath };
            for (int i = 0; i < paths.Length; i++)
            {
                string path = paths[i];
                try
                {
                    if (File.Exists(path))
                    {
                        File.Delete(path);
                        ReportOk("deleted hardlink: " + path);
                    }
                    else
                    {
                        ReportOk("hardlink not present: " + path);
                    }
                }
                catch (Exception ex)
                {
                    ReportFail("hardlink " + path + ": " + ex.Message);
                    failures.Add("hardlink " + path + ": " + ex.Message);
                }
            }
        }

        private static void RemoveUninstallKey(List<string> failures)
        {
            try
            {
                string overridePath = null;
#if BLITZ_NOADS_TEST_HOOKS
                overridePath = Environment.GetEnvironmentVariable(
                    "BLITZ_NOADS_TEST_UNINSTALL_KEY_PATH");
#endif
                string fullPath = string.IsNullOrWhiteSpace(overridePath)
                    ? UninstallKeyPath + "\\" + UninstallKeyName
                    : NormalizeCurrentUserKeyPath(overridePath.Trim());
                int split = fullPath.LastIndexOf('\\');
                if (split <= 0)
                {
                    throw new InvalidOperationException("invalid uninstall key path: " + fullPath);
                }
                string parentPath = fullPath.Substring(0, split);
                string leaf = fullPath.Substring(split + 1);
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(parentPath, true))
                {
                    if (key == null || key.OpenSubKey(leaf, false) == null)
                    {
                        ReportOk("uninstall registry key not present");
                        return;
                    }
                    key.DeleteSubKeyTree(leaf, false);
                    ReportOk("deleted uninstall registry key: HKCU\\" + fullPath);
                }
            }
            catch (Exception ex)
            {
                ReportFail("uninstall registry key: " + ex.Message);
                failures.Add("uninstall registry key: " + ex.Message);
            }
        }

        private static string NormalizeCurrentUserKeyPath(string path)
        {
            if (path.StartsWith("HKCU:\\", StringComparison.OrdinalIgnoreCase))
            {
                return path.Substring("HKCU:\\".Length).Trim('\\');
            }
            if (path.StartsWith("HKEY_CURRENT_USER\\", StringComparison.OrdinalIgnoreCase))
            {
                return path.Substring("HKEY_CURRENT_USER\\".Length).Trim('\\');
            }
            return path.Trim('\\');
        }

        private static void RemoveStartMenu(string startMenuDir, List<string> failures)
        {
            try
            {
                if (!Directory.Exists(startMenuDir))
                {
                    ReportOk("Start Menu folder not present: " + startMenuDir);
                    return;
                }

                for (int i = 0; i < StartMenuNames.Length; i++)
                {
                    string lnk = Path.Combine(startMenuDir, StartMenuNames[i]);
                    if (!File.Exists(lnk))
                    {
                        continue;
                    }
                    try
                    {
                        File.Delete(lnk);
                        ReportOk("deleted Start Menu shortcut: " + lnk);
                    }
                    catch (Exception ex)
                    {
                        ReportFail("Start Menu shortcut " + lnk + ": " + ex.Message);
                        failures.Add("Start Menu shortcut " + lnk + ": " + ex.Message);
                    }
                }

                if (Directory.GetFileSystemEntries(startMenuDir).Length == 0)
                {
                    Directory.Delete(startMenuDir, false);
                    ReportOk("removed Start Menu folder: " + startMenuDir);
                }
                else
                {
                    ReportWarn("Start Menu folder kept (other entries): " + startMenuDir);
                }
            }
            catch (Exception ex)
            {
                ReportFail("Start Menu folder: " + ex.Message);
                failures.Add("Start Menu folder: " + ex.Message);
            }
        }

        private static void DeleteTreeWithRetry(string path, string label, List<string> failures)
        {
            try
            {
                if (!Directory.Exists(path))
                {
                    ReportOk(label + " not present: " + path);
                    return;
                }
                try
                {
                    Directory.Delete(path, true);
                    ReportOk("deleted " + label + ": " + path);
                }
                catch (Exception)
                {
                    // A just-exited helper may still hold a handle briefly.
                    Thread.Sleep(500);
                    Directory.Delete(path, true);
                    ReportOk("deleted " + label + " after retry: " + path);
                }
            }
            catch (Exception ex)
            {
                ReportFail(label + " leftover " + path + ": " + ex.Message);
                failures.Add(label + " leftover " + path + ": " + ex.Message);
            }
        }
    }

    // ---------- Fluent 2 design tokens (same visual language as Setup) ----------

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
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(
                    @"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"))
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

    internal sealed class CleanForm : Form
    {
        private readonly FluentPalette _pal;
        private readonly CleanTargets _targets;
        private readonly BackgroundWorker _worker;
        private Panel _optionsPanel;
        private Panel _progressPanel;
        private Panel _donePanel;
        private Label _statusLabel;
        private Label _doneHeading;
        private Label _doneBody;
        private StatusCircle _doneCircle;
        private TextBox _logBox;
        private FluentProgressBar _bar;
        private FluentButton _btnRemove;
        private FluentButton _btnCancel;
        private FluentButton _btnClose;
        private FluentButton _btnProgressCancel;
        private FluentCheckBox _chkCache;
        private System.Windows.Forms.Timer _marqueeTimer;
        private System.Windows.Forms.Timer _fadeTimer;
        private System.Windows.Forms.Timer _timeoutTimer;
        private bool _completed;
        private bool _cancelTimedOut;
        private bool _closeWhenCancelled;

        public int ExitCode { get; private set; }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            // Closing while the worker runs: ask first, then cancel + kill the
            // child and defer the close until the worker reports cancelled.
            if (_worker != null && _worker.IsBusy)
            {
                DialogResult answer = MessageBox.Show(
                    "Cleanup is still running. Cancel it?",
                    "Blitz NoAds Clean",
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
            // Closing the window before the result page (X button, Alt+F4,
            // Cancel, Esc) means the user cancelled: report it as a failure
            // exit unless the run already finished and set its own code.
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
            Clean.KillActiveProcess();
            if (_statusLabel != null) { _statusLabel.Text = "Cancelling..."; }
        }

        private void RequestCancelWithConfirm()
        {
            if (_worker == null || !_worker.IsBusy) { return; }
            DialogResult answer = MessageBox.Show(
                "Cancel cleanup?",
                "Blitz NoAds Clean",
                MessageBoxButtons.YesNo,
                MessageBoxIcon.Question);
            if (answer != DialogResult.Yes) { return; }
            ExitCode = 1;
            RequestWorkerCancel();
        }

        public CleanForm()
        {
            _pal = FluentPalette.SystemPrefersDark() ? FluentPalette.Dark() : FluentPalette.Light();
            _targets = Clean.ComputeTargets();

            Text = "Blitz NoAds Clean";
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
            Panel rightHost = new Panel
            {
                Location = new Point(300, 0),
                Size = new Size(620, 600),
                Anchor = AnchorStyles.Top | AnchorStyles.Bottom | AnchorStyles.Left | AnchorStyles.Right,
                BackColor = _pal.AppBg
            };
            Controls.Add(rightHost);
            BuildOptionsPanel(rightHost);
            BuildProgressPanel(rightHost);
            BuildDonePanel(rightHost);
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

            _btnRemove.Click += delegate { StartCleanup(); };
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
            try { _btnRemove.Focus(); }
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
            PictureBox logo = new PictureBox
            {
                Location = new Point(80, 64),
                Size = new Size(140, 140),
                SizeMode = PictureBoxSizeMode.Zoom
            };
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
            rail.Controls.Add(brand);

            Label tagline = MakeLabel(
                "Remove the ad-blocking add-on.\r\nBlitz itself stays installed.",
                10.5f, false, Color.FromArgb(185, 192, 232));
            tagline.Location = new Point(20, 262);
            tagline.Size = new Size(260, 48);
            tagline.TextAlign = ContentAlignment.TopCenter;
            rail.Controls.Add(tagline);

            Label footer = MakeLabel("Cleanup tool", 9f, false, Color.FromArgb(140, 150, 190));
            footer.Location = new Point(20, 552);
            footer.Size = new Size(260, 24);
            footer.TextAlign = ContentAlignment.MiddleCenter;
            rail.Controls.Add(footer);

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

        private void BuildOptionsPanel(Panel host)
        {
            _optionsPanel = new Panel { Dock = DockStyle.Fill, BackColor = _pal.AppBg };
            int x = 36;

            Label heading = MakeLabel("Remove Blitz NoAds", 20f, true, _pal.Text);
            heading.Location = new Point(x, 24);
            _optionsPanel.Controls.Add(heading);

            Label desc = MakeLabel(
                "This removes the Blitz NoAds app, its launcher shortcuts, the IFEO debugger " +
                "values and the BlitzReal.exe hardlinks. The real Blitz install is not touched.",
                10.5f, false, _pal.TextSecondary);
            desc.Location = new Point(x, 64);
            desc.AutoSize = false; desc.Size = new Size(548, 44);
            _optionsPanel.Controls.Add(desc);

            Label targetsCaption = MakeLabel("What will be removed", 11f, true, _pal.Text);
            targetsCaption.Location = new Point(x, 116);
            _optionsPanel.Controls.Add(targetsCaption);

            CardPanel summary = new CardPanel { Palette = _pal, Location = new Point(x, 140), Size = new Size(548, 152) };
            AddSummaryRow(summary, 14, "App directory", _targets.AppDir);
            AddSummaryRow(summary, 40, "IFEO entries", "Blitz.exe Debugger values (HKLM, both registry views)");
            AddSummaryRow(summary, 66, "Hardlinks", _targets.HardlinkReal + " + BlitzReal_wer.dll");
            AddSummaryRow(summary, 92, "Uninstall entry", "HKCU\\" + Clean.UninstallKeyPath + "\\" + Clean.UninstallKeyName);
            AddSummaryRow(summary, 118, "Start Menu", _targets.StartMenuDir);
            _optionsPanel.Controls.Add(summary);

            Label optionsCaption = MakeLabel("Options", 11f, true, _pal.Text);
            optionsCaption.Location = new Point(x, 306);
            _optionsPanel.Controls.Add(optionsCaption);

            CardPanel cacheCard = new CardPanel { Palette = _pal, Location = new Point(x, 330), Size = new Size(548, 74) };
            _chkCache = new FluentCheckBox
            {
                Palette = _pal,
                Text = "Also wipe Blitz cache (Cache, Code Cache, Service Worker)",
                Checked = true
            };
            _chkCache.AccessibleName = "Also wipe Blitz cache, code cache and service worker data";
            _chkCache.Location = new Point(16, 10);
            _chkCache.Size = new Size(cacheCard.Width - 32, 28);
            cacheCard.Controls.Add(_chkCache);
            Label cacheDesc = MakeLabel(
                "Removes cached web content Blitz can rebuild. Nothing else is affected.",
                9.5f, false, _pal.TextSecondary);
            cacheDesc.BackColor = _pal.Surface;
            cacheDesc.Location = new Point(48, 42);
            cacheDesc.Size = new Size(cacheCard.Width - 64, 20);
            cacheCard.Controls.Add(cacheDesc);
            _optionsPanel.Controls.Add(cacheCard);

            Label note = MakeLabel(
                "Blitz itself stays installed and keeps working without the add-on.",
                9.5f, false, _pal.TextSecondary);
            note.Location = new Point(x, 416);
            _optionsPanel.Controls.Add(note);

            string profileWarning = Clean.GetProfileMismatchWarning();
            if (!string.IsNullOrEmpty(profileWarning))
            {
                Label warning = MakeLabel(profileWarning, 9.5f, true, _pal.Danger);
                warning.Location = new Point(x, 448);
                warning.AutoSize = false; warning.Size = new Size(548, 44);
                _optionsPanel.Controls.Add(warning);
            }

            _btnRemove = new FluentButton
            {
                Palette = _pal,
                Primary = true,
                Text = "&Remove everything",
                Location = new Point(390, 508),
                Width = 194
            };
            _optionsPanel.Controls.Add(_btnRemove);
            _btnCancel = new FluentButton
            {
                Palette = _pal,
                Primary = false,
                Text = "&Cancel",
                Location = new Point(272, 508),
                Width = 108
            };
            _optionsPanel.Controls.Add(_btnCancel);

            host.Controls.Add(_optionsPanel);
        }

        private void AddSummaryRow(CardPanel card, int y, string caption, string value)
        {
            Label cap = MakeLabel(caption, 9.5f, true, _pal.TextSecondary);
            cap.BackColor = _pal.Surface;
            cap.AutoSize = false;
            cap.Location = new Point(14, y);
            cap.Size = new Size(148, 22);
            cap.TextAlign = ContentAlignment.MiddleLeft;
            card.Controls.Add(cap);

            Label val = MakeLabel(value, 9f, false, _pal.Text);
            val.Font = new Font("Consolas", 9f);
            val.BackColor = _pal.Surface;
            val.AutoSize = false;
            val.AutoEllipsis = true;
            val.Location = new Point(168, y);
            val.Size = new Size(368, 22);
            val.TextAlign = ContentAlignment.MiddleLeft;
            card.Controls.Add(val);
        }

        private void BuildProgressPanel(Panel host)
        {
            _progressPanel = new Panel { Dock = DockStyle.Fill, BackColor = _pal.AppBg };
            int x = 36;
            Label heading = MakeLabel("Removing...", 20f, true, _pal.Text);
            heading.Location = new Point(x, 30);
            _progressPanel.Controls.Add(heading);

            _statusLabel = MakeLabel("Preparing...", 10.5f, false, _pal.TextSecondary);
            _statusLabel.AccessibleName = "Cleanup status";
            _statusLabel.Location = new Point(x, 74);
            _statusLabel.AutoSize = false; _statusLabel.Size = new Size(548, 26);
            _progressPanel.Controls.Add(_statusLabel);

            _bar = new FluentProgressBar { Palette = _pal, Location = new Point(x, 112), Width = 548 };
            _bar.AccessibleName = "Cleanup progress";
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
                AccessibleName = "Cleanup log"
            };
            logCard.Controls.Add(_logBox);
            _progressPanel.Controls.Add(logCard);

            _btnProgressCancel = new FluentButton { Palette = _pal, Primary = false, Text = "&Cancel", Location = new Point(452, 512) };
            _btnProgressCancel.AccessibleName = "Cancel cleanup";
            _btnProgressCancel.Click += delegate { RequestCancelWithConfirm(); };
            _progressPanel.Controls.Add(_btnProgressCancel);
            host.Controls.Add(_progressPanel);
        }

        private void BuildDonePanel(Panel host)
        {
            _donePanel = new Panel { Dock = DockStyle.Fill, BackColor = _pal.AppBg };
            int x = 36;
            _doneCircle = new StatusCircle { Palette = _pal, Location = new Point(x, 40), Size = new Size(64, 64) };
            _donePanel.Controls.Add(_doneCircle);
            _doneHeading = MakeLabel("Blitz NoAds removed", 20f, true, _pal.Text);
            _doneHeading.Location = new Point(x + 84, 52);
            _donePanel.Controls.Add(_doneHeading);
            _doneBody = MakeLabel("", 10.5f, false, _pal.TextSecondary);
            _doneBody.Location = new Point(x, 128);
            _doneBody.AutoSize = false; _doneBody.Size = new Size(548, 330);
            _donePanel.Controls.Add(_doneBody);

            _btnClose = new FluentButton { Palette = _pal, Primary = true, Text = "&Close", Location = new Point(452, 512) };
            _btnClose.Click += delegate { Close(); };
            _donePanel.Controls.Add(_btnClose);
            host.Controls.Add(_donePanel);
        }

        private void ShowPage(Panel panel, bool fade)
        {
            _optionsPanel.Visible = panel == _optionsPanel;
            _progressPanel.Visible = panel == _progressPanel;
            _donePanel.Visible = panel == _donePanel;
            if (panel == _progressPanel) { ControlBox = false; }
            if (panel == _optionsPanel)
            {
                AcceptButton = _btnRemove;
                CancelButton = _btnCancel;
            }
            else if (panel == _progressPanel)
            {
                AcceptButton = null;
                CancelButton = _btnProgressCancel;
            }
            else if (panel == _donePanel)
            {
                AcceptButton = _btnClose;
                CancelButton = null;
            }
            if (fade)
            {
                Opacity = 0.55;
                _fadeTimer.Start();
            }
        }

        private void StartCleanup()
        {
            _cancelTimedOut = false;
            _bar.Value = 0;
            _bar.MarqueeMode = true;
            _statusLabel.Text = "Preparing...";
            ShowPage(_progressPanel, true);
            ControlBox = false;
            _marqueeTimer.Start();
            _timeoutTimer.Start();
            _worker.RunWorkerAsync(_chkCache.Checked);
        }

        private void WorkerDoWork(object sender, DoWorkEventArgs e)
        {
            BackgroundWorker worker = (BackgroundWorker)sender;
            bool wipeCache = e.Argument is bool ? (bool)e.Argument : false;
            Clean.LogSink = delegate(string line) { worker.ReportProgress(-1, "LOG:" + line); };
            Clean.ProgressSink = delegate(int percent, string label) { worker.ReportProgress(percent, label); };
            Clean.ActiveWorker = worker;
            try
            {
                e.Result = Clean.ExecuteCleanup(_targets, wipeCache);
                // Success commit wins: a cancel arriving after the uninstall
                // completed is not reported as a cancellation.
                if (worker.CancellationPending && !Clean.CleanupCommitted)
                {
                    e.Cancel = true;
                }
            }
            catch (OperationCanceledException)
            {
                e.Cancel = true;
            }
            finally
            {
                Clean.ActiveWorker = null;
                Clean.ProgressSink = null;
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
                ShowResult(true, "Removal cancelled",
                    (_cancelTimedOut
                        ? "Cleanup timed out after 10 minutes and was cancelled.\r\n\r\n"
                        : "Cleanup was cancelled.\r\n\r\n") +
                    "Blitz NoAds may be only partly removed. Run Clean again to finish.");
                return;
            }

            if (e.Error != null)
            {
                ShowResult(true, "Removal failed", "Something went wrong while removing Blitz NoAds:\r\n\r\n" + e.Error.Message);
                ExitCode = 1;
                return;
            }

            List<string> failures = e.Result as List<string>;
            if (failures == null || failures.Count > 0)
            {
                int count = failures == null ? 1 : failures.Count;
                StringBuilder body = new StringBuilder();
                body.Append("Blitz NoAds removal finished with ").Append(count).Append(" problem(s):\r\n\r\n");
                if (failures != null)
                {
                    for (int i = 0; i < failures.Count; i++)
                    {
                        body.Append("- ").Append(failures[i]).Append("\r\n");
                    }
                }
                body.Append("\r\nBlitz itself was left installed. The log above lists every step.");
                ShowResult(true, count == 1 ? "Removal finished with 1 problem" : "Removal finished with problems", body.ToString());
                ExitCode = 1;
                return;
            }

            _bar.Value = 100;
            _statusLabel.Text = "Done";
            ShowResult(false, "Blitz NoAds removed",
                "Blitz NoAds removed. Blitz itself was left installed.\r\n\r\n" +
                "The app tree, launcher shortcuts, IFEO debugger values and hardlinks are gone." +
                (_chkCache.Checked
                    ? "\r\nThe Blitz cache was wiped."
                    : "\r\nThe Blitz cache was kept."));
            ExitCode = 0;
            _completed = true;
        }

        private void ShowResult(bool isError, string heading, string body)
        {
            _completed = true;
            _doneCircle.IsError = isError;
            _doneCircle.Invalidate();
            _doneHeading.Text = heading;
            _doneBody.Text = body;
            _donePanel.Visible = true;
            ShowPage(_donePanel, true);
            _btnClose.Focus();
        }
    }
}
