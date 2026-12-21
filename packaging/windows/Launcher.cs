using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("Freedive for Windows")]
[assembly: AssemblyProduct("Freedive for Windows")]
[assembly: AssemblyDescription("Freedive for Windows (freedive-win) - Voice control with on-screen feedback")]
[assembly: AssemblyCompany("wawo-123")]
[assembly: AssemblyVersion("0.1.0.0")]
[assembly: AssemblyFileVersion("0.1.0.0")]

namespace Freedive.Windows
{
    internal static class Launcher
    {
        [STAThread]
        private static int Main(string[] args)
        {
            string home = AppDomain.CurrentDomain.BaseDirectory;
            string runtime = Path.Combine(home, "runtime");
            string python = Path.Combine(runtime, "pythonw.exe");
            try
            {
                if (!File.Exists(python))
                {
                    throw new FileNotFoundException("The bundled Python runtime is missing. Please reinstall Freedive.", python);
                }
                ProcessStartInfo info = new ProcessStartInfo();
                info.FileName = python;
                info.Arguments = "-B -m freedive.winapp.main " + QuoteArguments(args);
                info.WorkingDirectory = home;
                info.UseShellExecute = false;
                info.CreateNoWindow = true;
                info.EnvironmentVariables["PYTHONPATH"] = "";
                info.EnvironmentVariables["PYTHONHOME"] = "";
                info.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";
                Process process = Process.Start(info);
                if (process == null)
                {
                    throw new InvalidOperationException("Windows could not start the bundled Python runtime.");
                }
                return 0;
            }
            catch (Exception error)
            {
                MessageBox.Show(error.Message, "Freedive for Windows", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
        }

        private static string QuoteArguments(string[] args)
        {
            string result = "";
            foreach (string arg in args)
            {
                result += " " + Quote(arg);
            }
            return result;
        }

        private static string Quote(string value)
        {
            // Standard Windows command-line quoting for an argv element.
            if (value.Length > 0 && value.IndexOfAny(new char[] { ' ', '\t', '\n', '\v', '"' }) < 0)
            {
                return value;
            }
            string quoted = "\"";
            int backslashes = 0;
            foreach (char c in value)
            {
                if (c == '\\')
                {
                    backslashes++;
                }
                else if (c == '"')
                {
                    quoted += new string('\\', backslashes * 2 + 1) + '"';
                    backslashes = 0;
                }
                else
                {
                    if (backslashes > 0) quoted += new string('\\', backslashes);
                    backslashes = 0;
                    quoted += c;
                }
            }
            if (backslashes > 0) quoted += new string('\\', backslashes * 2);
            return quoted + "\"";
        }
    }
}
