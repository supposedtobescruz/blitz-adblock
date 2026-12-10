// Blitz NoAds Clean - removes the Blitz NoAds install, wiring and shortcuts.
//
// Built with the classic .NET Framework csc.exe, so this file sticks to C# 5
// syntax (no string interpolation, pattern matching or out variables).
//
// Blitz itself is left installed: only the extra BlitzNoAds app tree, the
// launcher shortcuts, the IFEO debugger values and the BlitzReal.exe hardlinks
// are removed. --dry-run prints the plan and changes nothing. --silent skips
// the confirmation prompt (used by the auto-updater); it never wipes caches.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using Microsoft.Win32;
using System.Threading;

namespace BlitzNoAds
{
    internal static class Clean
    {
        private const string IfeoParent =
            @"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options";
        private const string IfeoWowParent =
            @"SOFTWARE\Wow6432Node\Microsoft\Windows NT\CurrentVersion\Image File Execution Options";
        private const string UninstallKeyPath =
            @"Software\Microsoft\Windows\CurrentVersion\Uninstall";
        private const string UninstallKeyName = "BlitzNoAds";

        private static readonly string[] StartMenuNames = new string[]
        {
            "Blitz (no ads).lnk",
            "Uninstall BlitzNoAds.lnk",
            "BlitzNoAds Diagnose.lnk"
        };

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
                Console.Error.WriteLine("error: " + ex);
                return 1;
            }
        }

        private static int Run(bool dryRun, bool silent)
        {
            string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string appData = Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData);
            string programs = Environment.GetFolderPath(Environment.SpecialFolder.Programs);

            string appDir = GetInstallDir();
            // Default layout is %LOCALAPPDATA%\BlitzNoAds\app, so the app tree is
            // the parent. With the test override the override itself is the
            // tree root: never delete the parent of an arbitrary path.
            string rootDir = appDir;
            if (string.IsNullOrWhiteSpace(
                Environment.GetEnvironmentVariable("BLITZ_NOADS_INSTALL_DIR")))
            {
                string parent = Path.GetDirectoryName(appDir.TrimEnd(Path.DirectorySeparatorChar));
                if (!string.IsNullOrEmpty(parent))
                {
                    rootDir = parent;
                }
            }
            string scriptsDir = Path.Combine(appDir, "scripts");
            string uninstallScript = Path.Combine(scriptsDir, "uninstall.ps1");
            string blitzProgramsDir = GetBlitzInstallDir(localAppData);
            string hardlinkReal = Path.Combine(blitzProgramsDir, "BlitzReal.exe");
            string hardlinkWer = Path.Combine(blitzProgramsDir, "BlitzReal_wer.dll");
            string startMenuDir = GetStartMenuDir(programs);
            string cacheRoot = Path.Combine(appData, "Blitz");
            string[] cacheDirs = new string[]
            {
                Path.Combine(cacheRoot, "Cache"),
                Path.Combine(cacheRoot, "Code Cache"),
                Path.Combine(cacheRoot, "Service Worker")
            };

            Console.WriteLine("Blitz NoAds Clean" + (dryRun ? " (dry run)" : ""));
            Console.WriteLine("app dir: " + appDir);
            Console.WriteLine("uninstall script: " + uninstallScript);
            Console.WriteLine("IFEO key: HKLM\\" + IfeoParent + "\\Blitz.exe");
            Console.WriteLine("  delete Debugger value only when it contains BlitzNoAds");
            Console.WriteLine("IFEO key (Wow6432Node): HKLM\\" + IfeoWowParent + "\\Blitz.exe");
            Console.WriteLine("hardlink: " + hardlinkReal);
            Console.WriteLine("hardlink: " + hardlinkWer);
            Console.WriteLine("registry key: HKCU\\" + UninstallKeyPath + "\\" + UninstallKeyName);
            Console.WriteLine("Start Menu folder: " + startMenuDir);
            Console.WriteLine("app dir tree: " + rootDir);
            for (int i = 0; i < cacheDirs.Length; i++)
            {
                Console.WriteLine("cache dir: " + cacheDirs[i]);
            }
            string wipeEnv = Environment.GetEnvironmentVariable("BLITZ_NOADS_CACHE_WIPE");
            if (!string.IsNullOrEmpty(wipeEnv))
            {
                Console.WriteLine("BLITZ_NOADS_CACHE_WIPE=" +
                    (wipeEnv.Trim() == "1" ? "1" : "0"));
            }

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

            List<string> failures = new List<string>();

            // (1) Prefer the hash-known embedded uninstall copy. The installed
            // scripts are user-writable, so they are only executed when all
            // three files still match the embedded bytes. Otherwise the
            // embedded copies are written into the app scripts directory (never
            // %TEMP%) and run from there. Clean has no hosts-revert prompt, so
            // -RevertHosts is never passed here.
            string testArgs = BuildTestUninstallArgs();
            try
            {
                bool embeddedAvailable = HasEmbeddedUninstallResources();
                if (embeddedAvailable && File.Exists(uninstallScript) &&
                    InstalledScriptsMatchEmbedded(scriptsDir))
                {
                    ReportOk("using installed uninstall.ps1 (hash verified): " + uninstallScript);
                    int code = RunUninstall(uninstallScript, scriptsDir, testArgs);
                    if (code == 0)
                    {
                        ReportOk("uninstall.ps1 finished");
                    }
                    else
                    {
                        ReportWarn("uninstall.ps1 exited with code " + code + "; continuing");
                    }
                }
                else if (!embeddedAvailable)
                {
                    ReportWarn("embedded uninstall scripts not available; refusing to run the installed unverified copy");
                }
                else
                {
                    if (File.Exists(uninstallScript))
                    {
                        ReportWarn("installed uninstall scripts failed the embedded hash check; using embedded copies");
                    }
                    Directory.CreateDirectory(scriptsDir);
                    WriteEmbeddedResource("UninstallPs1", Path.Combine(scriptsDir, "uninstall.ps1"));
                    WriteEmbeddedResource("WiringStatePs1", Path.Combine(scriptsDir, "wiring_state.ps1"));
                    WriteEmbeddedResource("HostsRevertPs1", Path.Combine(scriptsDir, "hosts_revert.ps1"));
                    string embeddedScript = Path.Combine(scriptsDir, "uninstall.ps1");
                    string statePath = Path.Combine(Path.Combine(appDir, "build"), "wiring-state.json");
                    ReportOk("using embedded uninstall.ps1 (extracted to app dir): " + embeddedScript);
                    string extraArgs = "-Base \"" + scriptsDir + "\" -StatePath \"" + statePath + "\"" + testArgs;
                    int code = RunUninstall(embeddedScript, scriptsDir, extraArgs);
                    if (code == 0)
                    {
                        ReportOk("embedded uninstall.ps1 finished");
                    }
                    else
                    {
                        ReportWarn("embedded uninstall.ps1 exited with code " + code + "; continuing");
                    }
                }
            }
            catch (Exception ex)
            {
                ReportFail("uninstall.ps1: " + ex.Message);
                failures.Add("uninstall.ps1: " + ex.Message);
            }

            // (2) Remove only IFEO Debugger values that point at BlitzNoAds.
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
            DeleteHardlinks(hardlinkReal, hardlinkWer, failures);

            // (4) Remove the HKCU uninstall registration.
            RemoveUninstallKey(failures);

            // (5) Remove the Start Menu folder leftovers.
            RemoveStartMenu(startMenuDir, failures);

            // (6) Remove the extracted app tree with one lock retry.
            DeleteTreeWithRetry(rootDir, "app dir tree", failures);

            // (7) Optional cache wipe; only the three Blitz cache directories.
            if (wipeCache)
            {
                for (int i = 0; i < cacheDirs.Length; i++)
                {
                    DeleteTreeWithRetry(cacheDirs[i], "cache dir", failures);
                }
            }
            else
            {
                ReportOk("cache wipe not requested");
            }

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

        private static void ReportOk(string message)
        {
            Console.WriteLine("[ok] " + message);
        }

        private static void ReportWarn(string message)
        {
            Console.WriteLine("[warn] " + message);
        }

        private static void ReportFail(string message)
        {
            Console.WriteLine("[fail] " + message);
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
            string overrideDir = Environment.GetEnvironmentVariable("BLITZ_NOADS_INSTALL_DIR");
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

        private static string GetBlitzInstallDir(string localAppData)
        {
            string overrideDir = Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_BLITZ_INSTALL_DIR");
            if (!string.IsNullOrWhiteSpace(overrideDir))
            {
                return Path.GetFullPath(overrideDir.Trim());
            }
            return Path.Combine(Path.Combine(localAppData, "Programs"), "Blitz");
        }

        private static string GetStartMenuDir(string programs)
        {
            string overrideDir = Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_STARTMENU_DIR");
            if (!string.IsNullOrWhiteSpace(overrideDir))
            {
                return Path.GetFullPath(overrideDir.Trim());
            }
            return Path.Combine(programs, "BlitzNoAds");
        }

        private static bool SkipIfeoCleanup()
        {
            string skip = Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_SKIP_IFEO");
            if (!string.IsNullOrEmpty(skip) && skip.Trim() == "1")
            {
                return true;
            }
            return !string.IsNullOrWhiteSpace(
                Environment.GetEnvironmentVariable("BLITZ_NOADS_TEST_IFEO_ROOT_PATH"));
        }

        private static string BuildTestUninstallArgs()
        {
            // Only populated by the hermetic test overrides; a normal run keeps
            // the installed/embedded defaults of uninstall.ps1.
            StringBuilder args = new StringBuilder();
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
            return args.ToString();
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

        private static int RunUninstall(string scriptPath, string workingDirectory)
        {
            return RunUninstall(scriptPath, workingDirectory, null);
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
            process.WaitForExit();
            int exitCode = process.ExitCode;
            process.Dispose();
            return exitCode;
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
                string overridePath = Environment.GetEnvironmentVariable(
                    "BLITZ_NOADS_TEST_UNINSTALL_KEY_PATH");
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
}
