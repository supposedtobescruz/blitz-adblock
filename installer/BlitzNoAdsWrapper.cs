// IFEO debugger shim for Blitz: refreshes a hardlink to the real exe and
// launches it with the BlitzNoAds PAC (or loopback proxy), then exits. It is
// registered as the Image File Execution Options Debugger value for Blitz.exe,
// so every Blitz launch (shortcut, autostart, updater relaunch, deeplink)
// passes through here before the real process starts.
//
// The wrapper lives outside the Blitz install directory: the NSIS updater
// replaces that whole directory, which would delete a shim placed inside it.
//
// Flow:
//   1. argv[0] is the original exe path IFEO prepended; drop it and keep the
//      rest. Direct invocation (no such token) keeps every argument.
//   2. Keep <InstallDir>\BlitzReal.exe hardlinked to the current Blitz.exe
//      (and blitzreal_wer.dll to blitz_wer.dll). The launcher's process-name
//      checks accept both names.
//   3. BLITZADBLOCK_DISABLE=1 bypasses injection (escape hatch).
//   4. Child --type= launches are forwarded untouched.
//   5. Otherwise inject --proxy-pac-url=<PAC data URL> or
//      --proxy-server=127.0.0.1:<port> plus --disable-quic when the caller has
//      not supplied a proxy switch itself.
//   6. Never block: spawn the real exe and exit 0 at once.
//
// Every failure path fails open to the unmodified Blitz.exe: a shim that
// cannot run must not make Blitz unlaunchable, and it must never crash-loop.
//
// C# 5 only: compiled by the in-box .NET Framework csc.exe for Windows
// PowerShell 5.1 machines.

using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace BlitzNoAds
{
    internal sealed class WrapperConfig
    {
        public string TargetExeName;
        public string RealExeName;
        public string InstallDir;
        public string PacUrlFile;
        public string ProxyPortFile;

        public static WrapperConfig Load(string path)
        {
            if (string.IsNullOrEmpty(path) || !File.Exists(path))
            {
                return null;
            }

            string text = File.ReadAllText(path, Encoding.UTF8);
            JavaScriptSerializer serializer = new JavaScriptSerializer();
            Dictionary<string, object> data =
                serializer.DeserializeObject(text) as Dictionary<string, object>;
            if (data == null)
            {
                return null;
            }

            WrapperConfig config = new WrapperConfig();
            config.TargetExeName = GetString(data, "TargetExeName");
            config.RealExeName = GetString(data, "RealExeName");
            config.InstallDir = GetString(data, "InstallDir");
            config.PacUrlFile = GetString(data, "PacUrlFile");
            config.ProxyPortFile = GetString(data, "ProxyPortFile");

            if (string.IsNullOrEmpty(config.TargetExeName) ||
                string.IsNullOrEmpty(config.RealExeName) ||
                string.IsNullOrEmpty(config.InstallDir))
            {
                return null;
            }

            return config;
        }

        private static string GetString(Dictionary<string, object> data, string key)
        {
            object value;
            if (data.TryGetValue(key, out value) && value != null)
            {
                return Convert.ToString(value, CultureInfo.InvariantCulture);
            }

            return string.Empty;
        }
    }

    internal static class Program
    {
        private const string PacPrefix = "data:application/x-ns-proxy-autoconfig,";
        private const string DisableEnv = "BLITZADBLOCK_DISABLE";
        private const string ConfigEnv = "BLITZ_NOADS_WRAPPER_CONFIG";
        private const long LogRotationBytes = 1024 * 1024;

        private static readonly Encoding LogEncoding = new UTF8Encoding(false);
        private static string _logPath;

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        private static extern bool CreateHardLinkW(
            string newFileName,
            string existingFileName,
            IntPtr securityAttributes);

        [STAThread]
        private static int Main(string[] args)
        {
            string configPath = Environment.GetEnvironmentVariable(ConfigEnv);
            if (string.IsNullOrEmpty(configPath))
            {
                configPath = Path.Combine(AppDirectory(), "wrapper.config.json");
            }

            _logPath = ResolveLogPath(Path.GetDirectoryName(configPath));

            try
            {
                WrapperConfig config = null;
                try
                {
                    config = WrapperConfig.Load(configPath);
                }
                catch (Exception ex)
                {
                    Log("config load failed: " + ex.Message);
                }

                if (config == null)
                {
                    Log("config missing or invalid: " + configPath);
                    return FailOpenWithoutConfig(args);
                }

                return Run(config, args);
            }
            catch (Exception ex)
            {
                Log("unexpected failure: " + Describe(ex));
                return FailOpenWithoutConfig(args);
            }
        }

        private static int Run(WrapperConfig config, string[] args)
        {
            string targetPath = Path.Combine(config.InstallDir, config.TargetExeName);
            string realPath = Path.Combine(config.InstallDir, config.RealExeName);

            List<string> originalArgs = new List<string>();
            string argv0 = null;
            if (args.Length > 0 && EndsWithExeName(args[0], config.TargetExeName))
            {
                argv0 = args[0];
                for (int i = 1; i < args.Length; i++)
                {
                    originalArgs.Add(args[i]);
                }
            }
            else
            {
                for (int i = 0; i < args.Length; i++)
                {
                    originalArgs.Add(args[i]);
                }
            }

            string sourcePath = targetPath;
            if (!string.IsNullOrEmpty(argv0))
            {
                try
                {
                    if (File.Exists(argv0) && IsUnderDirectory(argv0, config.InstallDir))
                    {
                        sourcePath = argv0;
                    }
                }
                catch (Exception ex)
                {
                    Log("source path check failed: " + ex.Message);
                }
            }

            RefreshHardlink(sourcePath, realPath);
            RefreshWerHardlinks(config.InstallDir, config.TargetExeName, config.RealExeName);

            if (string.Equals(
                    Environment.GetEnvironmentVariable(DisableEnv),
                    "1",
                    StringComparison.Ordinal))
            {
                Log("kill-switch set; launching " + realPath + " unchanged");
                return SpawnOrFail(realPath, originalArgs, originalArgs, sourcePath);
            }

            if (HasTypeSwitch(originalArgs))
            {
                Log("child process launch; forwarding unchanged");
                return SpawnOrFail(realPath, originalArgs, originalArgs, sourcePath);
            }

            List<string> launchArgs = new List<string>(originalArgs);
            if (!HasProxySwitch(originalArgs))
            {
                string injected = BuildInjection(config);
                if (injected != null)
                {
                    launchArgs.Add(injected);
                    if (!HasArg(originalArgs, "--disable-quic"))
                    {
                        launchArgs.Add("--disable-quic");
                    }
                }
            }

            Log("launching " + realPath + " with " +
                launchArgs.Count.ToString(CultureInfo.InvariantCulture) + " argument(s)");
            return SpawnOrFail(realPath, launchArgs, originalArgs, sourcePath);
        }

        private static string BuildInjection(WrapperConfig config)
        {
            // Proxy mode is active only while the launcher's proxy-port.txt
            // names a live port: launch_noads.ps1 writes it after the proxy
            // listens and deletes it for PAC launches. A missing or stale file
            // falls back to the PAC instead of leaving Blitz unfiltered.
            if (!string.IsNullOrEmpty(config.ProxyPortFile))
            {
                string portText = ReadFirstLine(config.ProxyPortFile);
                int port;
                if (portText != null &&
                    int.TryParse(
                        portText.Trim(),
                        NumberStyles.Integer,
                        CultureInfo.InvariantCulture,
                        out port) &&
                    port > 0 &&
                    port <= 65535)
                {
                    if (IsLoopbackPortAlive(port))
                    {
                        return "--proxy-server=127.0.0.1:" +
                            port.ToString(CultureInfo.InvariantCulture);
                    }
                    Log("proxy port file names dead port " + port + "; using the PAC: " +
                        config.ProxyPortFile);
                }

                Log("proxy port file missing or invalid; using the PAC: " +
                    config.ProxyPortFile);
            }

            string pac = ReadFirstLine(config.PacUrlFile);
            if (pac == null)
            {
                Log("PAC URL file missing: " + config.PacUrlFile);
                return null;
            }

            pac = pac.Trim();
            if (!pac.StartsWith(PacPrefix, StringComparison.OrdinalIgnoreCase))
            {
                Log("PAC URL invalid; launching without injection");
                return null;
            }

            return "--proxy-pac-url=" + pac;
        }

        private static bool IsLoopbackPortAlive(int port)
        {
            TcpClient client = new TcpClient();
            try
            {
                IAsyncResult result = client.BeginConnect("127.0.0.1", port, null, null);
                if (!result.AsyncWaitHandle.WaitOne(300)) { return false; }
                client.EndConnect(result);
                return client.Connected;
            }
            catch
            {
                return false;
            }
            finally
            {
                try { client.Close(); } catch { }
            }
        }

        private static string ReadFirstLine(string path)
        {
            if (string.IsNullOrEmpty(path) || !File.Exists(path))
            {
                return null;
            }

            string text = File.ReadAllText(path, Encoding.UTF8);
            string[] lines = text.Split(new string[] { "\r\n", "\n" }, StringSplitOptions.None);
            return lines.Length > 0 ? lines[0] : string.Empty;
        }

        private static int SpawnOrFail(
            string realPath,
            List<string> launchArgs,
            List<string> fallbackArgs,
            string sourcePath)
        {
            try
            {
                Spawn(realPath, launchArgs);
                return 0;
            }
            catch (Exception ex)
            {
                Log("spawn failed (" + ex.Message + "); retrying real exe once");
            }

            try
            {
                System.Threading.Thread.Sleep(200);
                Spawn(realPath, launchArgs);
                return 0;
            }
            catch (Exception ex)
            {
                Log("spawn failed after retry (falling back to the intercepted exe would re-enter this wrapper via IFEO): " + Describe(ex));
                try
                {
                    MessageBox.Show(
                        "BlitzNoAds could not start Blitz." + Environment.NewLine +
                        realPath + Environment.NewLine + ex.Message,
                        "BlitzNoAds",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error);
                }
                catch (Exception)
                {
                    // A last-resort dialog failure must not change the exit path.
                }

                return 1;
            }
        }

        private static int FailOpenWithoutConfig(string[] args)
        {
            // IFEO always supplies the original exe path first. Without a usable
            // config that token is the only safe target left.
            if (args.Length == 0)
            {
                Log("no original exe token; nothing to launch");
                return 0;
            }

            List<string> passThrough = new List<string>();
            for (int i = 1; i < args.Length; i++)
            {
                passThrough.Add(args[i]);
            }

            // Never respawn args[0]: it is the IFEO-intercepted Blitz.exe and
            // would re-enter this wrapper forever. Use the BlitzReal sibling.
            string dir = Path.GetDirectoryName(args[0]);
            string realSibling = string.IsNullOrEmpty(dir) ? null : Path.Combine(dir, "BlitzReal.exe");
            if (realSibling == null || !File.Exists(realSibling))
            {
                Log("no config and no BlitzReal.exe sibling; refusing to respawn intercepted exe: " + args[0]);
                try
                {
                    MessageBox.Show(
                        "BlitzNoAds could not start Blitz." + Environment.NewLine +
                        "Wrapper configuration is missing and no BlitzReal.exe was found next to Blitz.exe.",
                        "BlitzNoAds",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error);
                }
                catch (Exception)
                {
                }
                return 1;
            }

            try
            {
                Spawn(realSibling, passThrough);
                Log("fail-open launch: " + realSibling);
                return 0;
            }
            catch (Exception ex)
            {
                Log("fail-open launch failed: " + Describe(ex));
                try
                {
                    MessageBox.Show(
                        "BlitzNoAds could not start Blitz." + Environment.NewLine +
                        ex.Message,
                        "BlitzNoAds",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error);
                }
                catch (Exception)
                {
                    // Ignore: exit code carries the failure.
                }

                return 1;
            }
        }

        private static void Spawn(string exePath, List<string> args)
        {
            ProcessStartInfo info = new ProcessStartInfo();
            info.FileName = exePath;
            info.UseShellExecute = false;
            info.RedirectStandardOutput = false;
            info.RedirectStandardError = false;
            info.Arguments = BuildArgumentString(args);
            Process.Start(info);
        }

        private static string BuildArgumentString(List<string> args)
        {
            StringBuilder builder = new StringBuilder();
            for (int i = 0; i < args.Count; i++)
            {
                if (i > 0)
                {
                    builder.Append(' ');
                }

                builder.Append(QuoteArgument(args[i]));
            }

            return builder.ToString();
        }

        private static string QuoteArgument(string value)
        {
            // CommandLineToArgvW compatible: quote only when the token would
            // otherwise split or carry a literal quote. Backslashes are literal
            // unless they precede a quote, where they must be doubled.
            if (string.IsNullOrEmpty(value))
            {
                return "\"\"";
            }

            if (value.IndexOf(' ') < 0 &&
                value.IndexOf('\t') < 0 &&
                value.IndexOf('"') < 0)
            {
                return value;
            }

            StringBuilder builder = new StringBuilder();
            builder.Append('"');
            int backslashes = 0;
            foreach (char ch in value)
            {
                if (ch == '\\')
                {
                    backslashes++;
                }
                else if (ch == '"')
                {
                    builder.Append('\\', backslashes * 2 + 1);
                    builder.Append('"');
                    backslashes = 0;
                }
                else
                {
                    if (backslashes > 0)
                    {
                        builder.Append('\\', backslashes);
                        backslashes = 0;
                    }

                    builder.Append(ch);
                }
            }

            if (backslashes > 0)
            {
                builder.Append('\\', backslashes * 2);
            }

            builder.Append('"');
            return builder.ToString();
        }

        private static void RefreshHardlink(string sourcePath, string realPath)
        {
            try
            {
                if (!File.Exists(sourcePath))
                {
                    Log("source exe missing; hardlink left alone: " + sourcePath);
                    return;
                }

                if (string.Equals(
                        Path.GetFullPath(sourcePath),
                        Path.GetFullPath(realPath),
                        StringComparison.OrdinalIgnoreCase))
                {
                    return;
                }

                bool refresh = !File.Exists(realPath);
                if (!refresh)
                {
                    refresh = LengthDiffers(sourcePath, realPath) ||
                        VersionDiffers(sourcePath, realPath) ||
                        WriteTimeDiffers(sourcePath, realPath);
                }

                if (!refresh)
                {
                    return;
                }

                string tmpLink = realPath + ".tmp-" + Guid.NewGuid().ToString("N").Substring(0, 8);
                try
                {
                    if (!CreateHardLinkW(tmpLink, sourcePath, IntPtr.Zero))
                    {
                        throw new Win32Exception(Marshal.GetLastWin32Error());
                    }
                    if (File.Exists(realPath))
                    {
                        File.Replace(tmpLink, realPath, null);
                    }
                    else
                    {
                        File.Move(tmpLink, realPath);
                    }
                }
                finally
                {
                    if (File.Exists(tmpLink))
                    {
                        try { File.Delete(tmpLink); } catch { }
                    }
                }

                Log("refreshed hardlink: " + realPath + " -> " + sourcePath);
            }
            catch (Exception ex)
            {
                Log("hardlink refresh failed: " + ex.Message);
            }
        }

        private static void RefreshWerHardlinks(
            string installDir,
            string targetExeName,
            string realExeName)
        {
            try
            {
                if (string.IsNullOrEmpty(installDir) || !Directory.Exists(installDir))
                {
                    return;
                }

                string targetBase = Path.GetFileNameWithoutExtension(targetExeName);
                string realBase = Path.GetFileNameWithoutExtension(realExeName);
                string realWerName = realBase.ToLowerInvariant() + "_wer.dll";

                foreach (string source in Directory.GetFiles(installDir, "*_wer.dll"))
                {
                    string name = Path.GetFileName(source);
                    if (!name.StartsWith(targetBase, StringComparison.OrdinalIgnoreCase))
                    {
                        continue;
                    }

                    string destination = Path.Combine(installDir, realWerName);
                    if (string.Equals(
                            Path.GetFullPath(source),
                            Path.GetFullPath(destination),
                            StringComparison.OrdinalIgnoreCase))
                    {
                        continue;
                    }

                    bool refresh = !File.Exists(destination) ||
                        LengthDiffers(source, destination) ||
                        WriteTimeDiffers(source, destination);
                    if (!refresh)
                    {
                        continue;
                    }

                    if (File.Exists(destination))
                    {
                        File.Delete(destination);
                    }

                    if (!CreateHardLinkW(destination, source, IntPtr.Zero))
                    {
                        throw new Win32Exception(Marshal.GetLastWin32Error());
                    }

                    Log("refreshed WER hardlink: " + destination);
                }
            }
            catch (Exception ex)
            {
                Log("WER hardlink refresh failed (non-fatal): " + ex.Message);
            }
        }

        private static bool LengthDiffers(string left, string right)
        {
            return new FileInfo(left).Length != new FileInfo(right).Length;
        }

        private static bool WriteTimeDiffers(string left, string right)
        {
            // An updater that rename-replaces Blitz.exe leaves the hardlink
            // pointing at the old inode, so the write times diverge. When
            // both paths share one inode the times always match. This
            // catches same-length updates whose PE padding hides the change
            // from the length and version-resource checks.
            return File.GetLastWriteTimeUtc(left) != File.GetLastWriteTimeUtc(right);
        }

        private static bool VersionDiffers(string left, string right)
        {
            FileVersionInfo leftInfo = FileVersionInfo.GetVersionInfo(left);
            FileVersionInfo rightInfo = FileVersionInfo.GetVersionInfo(right);
            return !string.Equals(
                    leftInfo.FileVersion ?? string.Empty,
                    rightInfo.FileVersion ?? string.Empty,
                    StringComparison.Ordinal) ||
                !string.Equals(
                    leftInfo.ProductVersion ?? string.Empty,
                    rightInfo.ProductVersion ?? string.Empty,
                    StringComparison.Ordinal);
        }

        private static bool EndsWithExeName(string path, string exeName)
        {
            if (string.IsNullOrEmpty(path) || string.IsNullOrEmpty(exeName))
            {
                return false;
            }

            string fileName;
            try
            {
                fileName = Path.GetFileName(path.Trim().Trim('"'));
            }
            catch (ArgumentException)
            {
                return false;
            }

            return string.Equals(fileName, exeName, StringComparison.OrdinalIgnoreCase);
        }

        private static bool IsUnderDirectory(string path, string directory)
        {
            string fullPath = Path.GetFullPath(path);
            string fullDir = Path.GetFullPath(directory).TrimEnd('\\', '/');
            if (string.Equals(fullPath, fullDir, StringComparison.OrdinalIgnoreCase))
            {
                return true;
            }

            return fullPath.StartsWith(
                fullDir + Path.DirectorySeparatorChar,
                StringComparison.OrdinalIgnoreCase);
        }

        private static bool HasTypeSwitch(List<string> args)
        {
            foreach (string arg in args)
            {
                if (arg.StartsWith("--type=", StringComparison.OrdinalIgnoreCase))
                {
                    return true;
                }
            }

            return false;
        }

        private static bool HasProxySwitch(List<string> args)
        {
            Regex pattern = new Regex(
                "^--proxy-(?:pac-url|server)=(?:\"[^\"]+\"|[^\\s\"]+)$",
                RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
            foreach (string arg in args)
            {
                if (pattern.IsMatch(arg))
                {
                    return true;
                }
            }

            return false;
        }

        private static bool HasArg(List<string> args, string name)
        {
            foreach (string arg in args)
            {
                if (string.Equals(arg, name, StringComparison.OrdinalIgnoreCase))
                {
                    return true;
                }
            }

            return false;
        }

        private static string AppDirectory()
        {
            return AppDomain.CurrentDomain.BaseDirectory;
        }

        private static string ResolveLogPath(string configDir)
        {
            List<string> candidates = new List<string>();
            if (!string.IsNullOrEmpty(configDir))
            {
                candidates.Add(Path.Combine(configDir, "build", "wrapper.log"));
            }

            string localAppData = Environment.GetFolderPath(
                Environment.SpecialFolder.LocalApplicationData);
            if (!string.IsNullOrEmpty(localAppData))
            {
                candidates.Add(Path.Combine(localAppData, "BlitzNoAds", "build", "wrapper.log"));
            }

            foreach (string candidate in candidates)
            {
                try
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(candidate));
                    return candidate;
                }
                catch (Exception)
                {
                    // Try the next candidate; logging is best effort.
                }
            }

            return candidates.Count > 0 ? candidates[candidates.Count - 1] : null;
        }

        private static void Log(string message)
        {
            if (string.IsNullOrEmpty(_logPath))
            {
                return;
            }

            try
            {
                RotateLog(_logPath);
                string line = string.Format(
                    CultureInfo.InvariantCulture,
                    "[{0}] {1}\r\n",
                    DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture),
                    message);
                File.AppendAllText(_logPath, line, LogEncoding);
            }
            catch (Exception)
            {
                // Logging must never affect the launch path.
            }
        }

        private static void RotateLog(string path)
        {
            try
            {
                FileInfo info = new FileInfo(path);
                if (!info.Exists || info.Length <= LogRotationBytes)
                {
                    return;
                }

                string backup = path + ".1";
                if (File.Exists(backup))
                {
                    File.Delete(backup);
                }

                File.Move(path, backup);
            }
            catch (Exception)
            {
                // A failed rotation is not fatal; the next append still works.
            }
        }

        private static string Describe(Exception ex)
        {
            return ex.GetType().Name + ": " + ex.Message;
        }
    }
}
