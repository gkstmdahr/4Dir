// 4Dir launcher (exe) v1.3.0 — 4Dir.vbs 와 같은 일을 하는 작은 실행 파일 (코드 서명용)
// - 1.3.0 (0.9.183): --new-window 와 폴더 경로만 4Dir 에 넘김 (스토어판 전용 실행 이름 4dir.exe --new-window → 새 창). 다른 옵션은 버림
// - 1.2.0 (0.9.136): 4Dir 에 QE_LAUNCHED_BY=exe:<이 exe 경로> 를 넘김 → 작업 표시줄 고정도 4Dir.exe 로 (vbs 가 막힌 PC)
// - 1.1.0: 다른 폴더의 바로가기 링크(심볼릭 링크 — winget 휴대용 설치 방식)로 실행돼도 진짜 4Dir 폴더를 찾음
//   (전엔 링크가 있는 폴더에서 bin 을 찾아 '프로그램 파일을 찾을 수 없음' 안내 창, 11/3 재현)
// - 1) 함께 들어 있는 runtime\pythonw.exe (배포판)
//   2) 없으면 PATH 의 pythonw.exe — 4Dir 를 돌릴 수 있을 때만 (Python 3.12+ 와 PySide6)
//   3) 그것도 없으면 안내 창(한국어 / 영어) + 받기 페이지 — 조용히 실패하지 않음
// - 배포판은 bin\main.pyc (컴파일본, 함께 든 파이썬 필요), 개발 폴더는 bin\main.py
// - 다른 프로그램을 내려받거나 설치하지 않음, 인터넷 접속 없음, 레지스트리 안 건드림
// - 로그: bin\log\launcher_exe.log (UTF-8)
// - 빌드: _build\make_launcher.py (윈도우 기본 csc.exe, 버전은 bin\main.py 의 QE_VERSION)
using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("4Dir")]
[assembly: AssemblyDescription("4Dir - 4-pane tabbed file manager")]
[assembly: AssemblyProduct("4Dir")]
[assembly: AssemblyCompany("4Dir project")]
[assembly: AssemblyCopyright("GPL-3.0 - https://4dir.net")]
[assembly: AssemblyVersion("@VER4@")]
[assembly: AssemblyFileVersion("@VER4@")]
[assembly: AssemblyInformationalVersion("@VER@")]

static class Launcher
{
    const string LAUNCHER_VER = "1.3.0";
    const string DL_URL = "https://github.com/gkstmdahr/4Dir/releases/latest";
    static string dir;
    static bool ko;

    static void L(string msg)
    {
        try
        {
            string b = Path.Combine(dir, "bin");
            if (!Directory.Exists(b)) return;
            string ld = Path.Combine(b, "log");
            Directory.CreateDirectory(ld);
            string p = Path.Combine(ld, "launcher_exe.log");
            if (File.Exists(p) && new FileInfo(p).Length > 200000) File.Delete(p);
            File.AppendAllText(p, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss ") + msg + "\r\n", new UTF8Encoding(false));
        }
        catch { }
    }

    static int Fail(string kind, string detail)
    {
        L("FAIL " + kind + " : " + detail);
        string m;
        if (kind == "noapp")
            m = ko ? "4Dir 프로그램 파일(bin 폴더)을 찾을 수 없습니다.\r\n\r\n압축을 전부 풀었는지 확인하거나, 배포판 zip 을 다시 받아 주세요."
                   : "4Dir program files (bin folder) were not found.\r\n\r\nMake sure the whole zip was extracted, or download the release zip again.";
        else
            m = ko ? "4Dir 를 실행하는 데 필요한 파일(runtime 폴더)이 없습니다.\r\n\r\n"
                     + "- 깃허브의 초록색 'Code > Download ZIP' 으로 받았다면 소스 코드만 들어 있습니다.\r\n"
                     + "  배포판 zip (4Dir_v....zip) 을 받아 주세요.\r\n"
                     + "- 백신이 runtime 폴더 안의 파일을 격리했을 수도 있습니다.\r\n\r\n"
                     + "[확인]을 누르면 받기 페이지를 엽니다."
                   : "The files needed to run 4Dir (runtime folder) are missing.\r\n\r\n"
                     + "- If you used GitHub's green 'Code > Download ZIP', that is source code only.\r\n"
                     + "  Please download the release zip (4Dir_v....zip).\r\n"
                     + "- Your antivirus may also have quarantined files in the runtime folder.\r\n\r\n"
                     + "Click OK to open the download page.";
        if (MessageBox.Show(m, "4Dir", MessageBoxButtons.OKCancel, MessageBoxIcon.Exclamation) == DialogResult.OK)
        {
            L("open download page");
            try { Process.Start(DL_URL); } catch (Exception e) { L("open page error " + e.Message); }
        }
        return 1;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern IntPtr CreateFileW(string name, uint access, uint share, IntPtr sa, uint disp, uint flags, IntPtr tmpl);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern uint GetFinalPathNameByHandleW(IntPtr h, StringBuilder buf, uint len, uint flags);
    [DllImport("kernel32.dll")]
    static extern bool CloseHandle(IntPtr h);

    // 1.1.0: 링크를 따라간 진짜 경로 (링크가 아니면 그대로). 실패하면 원래 경로
    static string RealPath(string p)
    {
        IntPtr h = CreateFileW(p, 0, 7, IntPtr.Zero, 3, 0x02000000, IntPtr.Zero);   // 읽기 권한 없이 열기만, 공유 전부, OPEN_EXISTING, BACKUP_SEMANTICS
        if (h == new IntPtr(-1)) return p;
        try
        {
            var sb = new StringBuilder(1024);
            uint n = GetFinalPathNameByHandleW(h, sb, (uint)sb.Capacity, 0);
            if (n == 0 || n >= sb.Capacity) return p;
            string r = sb.ToString();
            if (r.StartsWith(@"\\?\UNC\")) r = @"\\" + r.Substring(8);
            else if (r.StartsWith(@"\\?\")) r = r.Substring(4);
            return r;
        }
        finally { CloseHandle(h); }
    }

    static string FindPy()
    {
        string path = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (string raw in path.Split(';'))
        {
            string q = raw.Trim().Trim('"');
            // WindowsApps = 마이크로소프트 스토어 가짜 파일(실행하면 스토어가 열림)
            if (q == "" || q.IndexOf("\\WindowsApps", StringComparison.OrdinalIgnoreCase) >= 0) continue;
            try
            {
                string c = Path.Combine(q, "pythonw.exe");
                if (File.Exists(c)) return c;
            }
            catch { }
        }
        return "";
    }

    // 1.3.0: 넘길 인수 — 폴더(있는 것 하나)를 먼저, 그다음 --new-window. 끝이 \ 인 경로("D:\")는 따옴표가 깨지지 않게 \ 를 하나 더
    static string PassArgs(string[] av)
    {
        string d = "", n = "";
        foreach (string a in av)
        {
            if (a == "--new-window") n = " --new-window";
            else if (d == "" && a.IndexOf('"') < 0 && Directory.Exists(a)) { string f = Path.GetFullPath(a); d = " \"" + f + (f.EndsWith("\\") ? "\\" : "") + "\""; }
        }
        return d + n;
    }

    [STAThread]
    static int Main(string[] av)
    {
        string self = Assembly.GetExecutingAssembly().Location;
        string real = RealPath(self);
        dir = Path.GetDirectoryName(real);
        ko = CultureInfo.CurrentUICulture.TwoLetterISOLanguageName == "ko";
        L("launcher " + LAUNCHER_VER + " in " + dir + (string.Equals(real, self, StringComparison.OrdinalIgnoreCase) ? "" : " (via link " + self + ")"));

        string app = Path.Combine(dir, "bin", "main.py");
        if (!File.Exists(app)) app = Path.Combine(dir, "bin", "main.pyc");
        if (!File.Exists(app)) return Fail("noapp", dir + "\\bin\\main.py(c) missing");

        string py = Path.Combine(dir, "runtime", "pythonw.exe");
        if (!File.Exists(py))
        {
            if (app.EndsWith(".pyc", StringComparison.OrdinalIgnoreCase)) return Fail("noruntime", "release build without runtime\\pythonw.exe");
            py = FindPy();
            if (py == "") return Fail("noruntime", "no runtime, no pythonw.exe on PATH");
            int rc;
            try
            {
                var chk = new ProcessStartInfo(py, "-c \"import sys, PySide6; sys.exit(0 if sys.version_info >= (3, 12) else 3)\"");
                chk.UseShellExecute = false;
                chk.CreateNoWindow = true;
                using (var p = Process.Start(chk)) { p.WaitForExit(); rc = p.ExitCode; }
            }
            catch (Exception e) { rc = -1; L("check error " + e.Message); }
            L("check " + py + " rc=" + rc);
            if (rc != 0) return Fail("noruntime", py + " cannot run 4Dir (needs Python 3.12+ and PySide6), rc=" + rc);
        }
        string pass = PassArgs(av);
        L("start " + py + " " + app + pass);
        try
        {
            var si = new ProcessStartInfo(py, "\"" + app + "\"" + pass);
            si.UseShellExecute = false;
            si.WorkingDirectory = dir;
            si.EnvironmentVariables["QE_LAUNCHED_BY"] = "exe:" + self;   // 1.2.0 (링크로 켰으면 링크 경로 — 고정은 사용자가 누른 그 exe 로)
            Process.Start(si);
        }
        catch (Exception e) { L("start error " + e.Message); return Fail("noruntime", "start failed: " + e.Message); }
        return 0;
    }
}
