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

            string rootDir = Path.Combine(localAppData, "BlitzNoAds");
            string appDir = Path.Combine(rootDir, "app");
            string uninstallScript = Path.Combine(Path.Combine(appDir, "scripts"), "uninstall.ps1");
            string blitzProgramsDir = Path.Combine(Path.Combine(localAppData, "Programs"), "Blitz");
            string hardlinkReal = Path.Combine(blitzProgramsDir, "BlitzReal.exe");
            string hardlinkWer = Path.Combine(blitzProgramsDir, "BlitzReal_wer.dll");
            string startMenuDir = Path.Combine(programs, "BlitzNoAds");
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

            bool wipeCache = false;
            if (!silent)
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

            // (1) Run the recorded uninstall script when the extracted app is present.
            try
            {
                if (File.Exists(uninstallScript))
                {
                    int code = RunUninstall(uninstallScript, appDir);
                    if (code == 0)
                    {
                        ReportOk("uninstall.ps1 finished");
                    }
                    else
                    {
                        ReportWarn("uninstall.ps1 exited with code " + code + "; continuing");
                    }
                }
                else
                {
                    ReportOk("uninstall.ps1 not present; skipped");
                }
            }
            catch (Exception ex)
            {
                ReportFail("uninstall.ps1: " + ex.Message);
                failures.Add("uninstall.ps1: " + ex.Message);
            }

            // (2) Remove only IFEO Debugger values that point at BlitzNoAds.
            CleanIfeo(IfeoParent, failures);
            CleanIfeo(IfeoWowParent, failures);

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

        private static int RunUninstall(string scriptPath, string workingDirectory)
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
            info.Arguments = "-NoProfile -ExecutionPolicy Bypass -File \"" + scriptPath + "\"";
            info.WorkingDirectory = workingDirectory;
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
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(UninstallKeyPath, true))
                {
                    if (key == null || key.OpenSubKey(UninstallKeyName, false) == null)
                    {
                        ReportOk("uninstall registry key not present");
                        return;
                    }
                    key.DeleteSubKeyTree(UninstallKeyName, false);
                    ReportOk("deleted uninstall registry key: HKCU\\" + UninstallKeyPath + "\\" + UninstallKeyName);
                }
            }
            catch (Exception ex)
            {
                ReportFail("uninstall registry key: " + ex.Message);
                failures.Add("uninstall registry key: " + ex.Message);
            }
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
