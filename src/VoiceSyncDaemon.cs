using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows;
using System.Windows.Automation;

namespace Spacedive
{
    internal enum EDataFlow { eRender = 0, eCapture = 1, eAll = 2 }
    internal enum ERole { eConsole = 0, eMultimedia = 1, eCommunications = 2 }

    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    internal class MMDeviceEnumeratorComObject { }

    [ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IMMDeviceEnumerator
    {
        int EnumAudioEndpoints(EDataFlow dataFlow, uint dwStateMask, out IntPtr ppDevices);
        int GetDefaultAudioEndpoint(EDataFlow dataFlow, ERole role, out IMMDevice ppEndpoint);
    }

    [ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IMMDevice
    {
        int Activate(ref Guid iid, uint dwClsCtx, IntPtr pActivationParams, [MarshalAs(UnmanagedType.IUnknown)] out object ppInterface);
    }

    [ComImport, Guid("C02216F6-8C67-4B5B-9D00-D008E73E0064"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioMeterInformation
    {
        int GetPeakValue(out float pfPeak);
    }

    [ComImport, Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioSessionManager2
    {
        int GetAudioSessionControl(IntPtr AudioSessionGuid, uint StreamFlags, out IntPtr SessionControl);
        int GetSimpleAudioVolume(IntPtr AudioSessionGuid, uint StreamFlags, out IntPtr AudioVolume);
        int GetSessionEnumerator(out IAudioSessionEnumerator SessionEnum);
    }

    [ComImport, Guid("E2F5BB11-0570-40CA-ACDD-3AA01277DEE8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioSessionEnumerator
    {
        int GetCount(out int SessionCount);
        int GetSession(int SessionCount, out IAudioSessionControl Session);
    }

    [ComImport, Guid("F4B1A599-7266-4319-A8CA-E70ACB11E8CD"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioSessionControl
    {
        int GetState(out int pRetVal);
    }

    [ComImport, Guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioSessionControl2
    {
        int GetState(out int pRetVal);
        int GetDisplayName([MarshalAs(UnmanagedType.LPWStr)] out string pRetVal);
        int SetDisplayName([MarshalAs(UnmanagedType.LPWStr)] string Value, IntPtr EventContext);
        int GetIconPath([MarshalAs(UnmanagedType.LPWStr)] out string pRetVal);
        int SetIconPath([MarshalAs(UnmanagedType.LPWStr)] string Value, IntPtr EventContext);
        int GetGroupingParam(out Guid pRetVal);
        int SetGroupingParam(ref Guid Override, IntPtr EventContext);
        int RegisterAudioSessionNotification(IntPtr NewNotifications);
        int UnregisterAudioSessionNotification(IntPtr NewNotifications);
        int GetSessionIdentifier([MarshalAs(UnmanagedType.LPWStr)] out string pRetVal);
        int GetSessionInstanceIdentifier([MarshalAs(UnmanagedType.LPWStr)] out string pRetVal);
        int GetProcessId(out uint pRetVal);
        int IsSystemSoundsSession();
        int SetDuckingPreference(bool optOut);
    }

    [ComImport, Guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioClient
    {
        int Initialize(int ShareMode, uint StreamFlags, long hnsBufferDuration, long hnsPeriodicity, IntPtr pFormat, IntPtr AudioSessionGuid);
        int GetBufferSize(out uint pNumBufferFrames);
        int GetStreamLatency(out long phnsLatency);
        int GetCurrentPadding(out uint pNumPaddingFrames);
        int IsFormatSupported(int ShareMode, IntPtr pFormat, out IntPtr ppClosestMatch);
        int GetMixFormat(out IntPtr ppDeviceFormat);
        int GetDevicePeriod(out long phnsDefaultDevicePeriod, out long phnsMinimumDevicePeriod);
        int Start();
        int Stop();
        int Reset();
        int SetEventHandle(IntPtr eventHandle);
        int GetService(ref Guid riid, [MarshalAs(UnmanagedType.IUnknown)] out object ppv);
    }

    [ComImport, Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IAudioCaptureClient
    {
        int GetBuffer(out IntPtr ppData, out uint pNumFramesToRead, out uint pdwFlags, out ulong pu64DevicePosition, out ulong pu64QPCPosition);
        int ReleaseBuffer(uint NumFramesRead);
        int GetNextPacketSize(out uint pNumFramesInNextPacket);
    }

    [StructLayout(LayoutKind.Sequential, Pack = 1)]
    internal struct WAVEFORMATEX
    {
        public ushort wFormatTag;
        public ushort nChannels;
        public uint nSamplesPerSec;
        public uint nAvgBytesPerSec;
        public ushort nBlockAlign;
        public ushort wBitsPerSample;
        public ushort cbSize;
    }

    internal static class ComReleaseHelper
    {
        public static void Release<T>(ref T obj) where T : class
        {
            T cur = obj;
            obj = null;
            if (cur != null)
            {
                try
                {
                    if (Marshal.IsComObject(cur))
                        Marshal.ReleaseComObject(cur);
                }
                catch { }
            }
        }
    }

    /// <summary>
    /// Zero-allocation shared-mode WASAPI 3-band analyzer with on-demand start/stop lifecycle.
    /// Converts IEEE-754 float32 / PCM16 samples directly in-place without heap allocations.
    /// </summary>
    internal sealed class SharedBandAnalyzer : IDisposable
    {
        [StructLayout(LayoutKind.Explicit)]
        private struct FloatIntUnion
        {
            [FieldOffset(0)]
            public int Bits;
            [FieldOffset(0)]
            public float Value;
        }

        private IAudioClient _client;
        private IAudioCaptureClient _capture;
        private int _channels;
        private int _sampleRate;
        private int _bytesPerSample;
        private bool _isFloat;
        private float _lpLow;
        private float _lpMid;
        private double _resamplePhase;
        private bool _active;

        public float BandLow;
        public float BandMid;
        public float BandHigh;
        public float Rms;

        public bool IsActive
        {
            get { return _active && _capture != null; }
        }

        public static float Int32BitsToSingle(int bits)
        {
            if (bits == 0) return 0f;
            FloatIntUnion u;
            u.Value = 0f;
            u.Bits = bits;
            return u.Value;
        }

        public bool Init(IMMDevice dev, bool loopback)
        {
            StopAndRelease();
            if (dev == null) return false;
            IntPtr fmtPtr = IntPtr.Zero;
            try
            {
                Guid iidClient = typeof(IAudioClient).GUID;
                object obj;
                if (dev.Activate(ref iidClient, 0x17, IntPtr.Zero, out obj) != 0 || obj == null)
                    return false;
                _client = (IAudioClient)obj;

                if (_client.GetMixFormat(out fmtPtr) != 0 || fmtPtr == IntPtr.Zero)
                {
                    StopAndRelease();
                    return false;
                }
                WAVEFORMATEX wfx = (WAVEFORMATEX)Marshal.PtrToStructure(fmtPtr, typeof(WAVEFORMATEX));
                _channels = Math.Max(1, (int)wfx.nChannels);
                _sampleRate = Math.Max(8000, (int)wfx.nSamplesPerSec);
                _bytesPerSample = Math.Max(2, (int)(wfx.wBitsPerSample / 8));
                _isFloat = (wfx.wFormatTag == 3) || (wfx.wFormatTag == 0xFFFE && wfx.wBitsPerSample == 32);

                uint flags = loopback ? 0x00020000u : 0u;
                int hr = _client.Initialize(0, flags, 500000, 0, fmtPtr, IntPtr.Zero); // 50ms shared buffer
                Marshal.FreeCoTaskMem(fmtPtr);
                fmtPtr = IntPtr.Zero;
                if (hr != 0)
                {
                    StopAndRelease();
                    return false;
                }

                Guid iidCap = typeof(IAudioCaptureClient).GUID;
                object capObj;
                if (_client.GetService(ref iidCap, out capObj) != 0 || capObj == null)
                {
                    StopAndRelease();
                    return false;
                }
                _capture = (IAudioCaptureClient)capObj;
                if (_client.Start() != 0)
                {
                    StopAndRelease();
                    return false;
                }
                _lpLow = 0f;
                _lpMid = 0f;
                _resamplePhase = 0.0;
                _active = true;
                return true;
            }
            catch
            {
                if (fmtPtr != IntPtr.Zero)
                {
                    try { Marshal.FreeCoTaskMem(fmtPtr); } catch { }
                }
                StopAndRelease();
                return false;
            }
        }

        private float ReadSampleInPlace(IntPtr fp)
        {
            float s = 0f;
            if (_isFloat)
            {
                int bits = Marshal.ReadInt32(fp);
                s = Int32BitsToSingle(bits);
            }
            else if (_bytesPerSample == 2)
            {
                s = Marshal.ReadInt16(fp) * (1.0f / 32768.0f);
            }
            else if (_bytesPerSample == 4)
            {
                s = Marshal.ReadInt32(fp) * (1.0f / 2147483648.0f);
            }
            if (float.IsNaN(s) || float.IsInfinity(s))
                return 0f;
            return s;
        }

        public bool DrainAndMeasure(List<short> out16kPcm)
        {
            if (!_active || _capture == null) return false;
            try
            {
                double sumSq = 0, sumLow = 0, sumMid = 0, sumHigh = 0;
                int bandSamples = 0;
                double step16k = (double)_sampleRate / 16000.0;
                uint packetFrames;
                int guard = 0;

                int hrNext = _capture.GetNextPacketSize(out packetFrames);
                if (hrNext != 0)
                {
                    // Device invalidated / disconnected (e.g., AUDCLNT_E_DEVICE_INVALIDATED)
                    StopAndRelease();
                    return false;
                }

                while (packetFrames > 0 && guard++ < 24)
                {
                    IntPtr dataPtr;
                    uint numFrames, flags;
                    ulong devPos, qpcPos;
                    if (_capture.GetBuffer(out dataPtr, out numFrames, out flags, out devPos, out qpcPos) != 0)
                        break;

                    bool silent = (flags & 0x2) != 0;
                    int nFrames = (int)numFrames;
                    int frameStride = _channels * _bytesPerSample;

                    if (out16kPcm != null && nFrames > 0)
                    {
                        while (_resamplePhase < nFrames)
                        {
                            int fIdx = (int)_resamplePhase;
                            float s = (!silent && dataPtr != IntPtr.Zero)
                                ? ReadSampleInPlace(IntPtr.Add(dataPtr, fIdx * frameStride))
                                : 0f;
                            float boosted = s * 1.35f;
                            if (boosted > 1f) boosted = 1f;
                            else if (boosted < -1f) boosted = -1f;
                            int pcm16 = (int)Math.Round(boosted * 32767f);
                            out16kPcm.Add((short)pcm16);
                            _resamplePhase += step16k;
                        }
                        _resamplePhase -= nFrames;
                        if (_resamplePhase < 0) _resamplePhase = 0;
                    }

                    if (!silent && dataPtr != IntPtr.Zero && nFrames > 0)
                    {
                        int frameStep = Math.Max(1, nFrames / 240);
                        for (int f = 0; f < nFrames; f += frameStep)
                        {
                            float s = ReadSampleInPlace(IntPtr.Add(dataPtr, f * frameStride));

                            _lpLow += 0.06f * (s - _lpLow);
                            _lpMid += 0.30f * (s - _lpMid);
                            float low = _lpLow;
                            float mid = _lpMid - _lpLow;
                            float high = s - _lpMid;

                            sumSq += s * s;
                            sumLow += low * low;
                            sumMid += mid * mid;
                            sumHigh += high * high;
                            bandSamples++;
                        }
                    }

                    _capture.ReleaseBuffer(numFrames);
                    if (_capture.GetNextPacketSize(out packetFrames) != 0)
                    {
                        StopAndRelease();
                        return false;
                    }
                }

                if (bandSamples > 0)
                {
                    Rms = (float)Math.Min(1.0, Math.Sqrt(sumSq / bandSamples) * 3.6);
                    BandLow = (float)Math.Min(1.0, Math.Sqrt(sumLow / bandSamples) * 4.4);
                    BandMid = (float)Math.Min(1.0, Math.Sqrt(sumMid / bandSamples) * 5.2);
                    BandHigh = (float)Math.Min(1.0, Math.Sqrt(sumHigh / bandSamples) * 6.5);
                }
                else
                {
                    Rms *= 0.72f;
                    BandLow *= 0.72f;
                    BandMid *= 0.72f;
                    BandHigh *= 0.72f;
                }
                return true;
            }
            catch
            {
                StopAndRelease();
                return false;
            }
        }

        public void StopAndRelease()
        {
            _active = false;
            Rms = 0f;
            BandLow = 0f;
            BandMid = 0f;
            BandHigh = 0f;
            _lpLow = 0f;
            _lpMid = 0f;
            try
            {
                if (_client != null)
                {
                    try { _client.Stop(); } catch { }
                    try { _client.Reset(); } catch { }
                }
            }
            catch { }
            ComReleaseHelper.Release(ref _capture);
            ComReleaseHelper.Release(ref _client);
        }

        public void Dispose()
        {
            StopAndRelease();
        }
    }

    public static class VoiceTextAssembler
    {
        private static readonly Regex MultiSpace = new Regex(@"[ \t]{2,}", RegexOptions.Compiled);
        private static readonly Regex ThinkingStatusTokenRx = new Regex(
            @"^(Thinking|Processing|Working|Reasoning|Analyzing|Generating)(\.{0,3}|\u2026)?$",
            RegexOptions.Compiled | RegexOptions.IgnoreCase);

        public static bool IsThinkingStatusToken(string raw)
        {
            if (string.IsNullOrWhiteSpace(raw)) return false;
            return ThinkingStatusTokenRx.IsMatch(raw.Trim());
        }

        /// <summary>
        /// Pure, unit-testable token assembler that reconstructs 100% of Alice's animated word/space
        /// UIA Text spans without ever dropping or splitting words across line wraps.
        /// </summary>
        public static string AssembleParagraphTokens(IList<string> rawTokens)
        {
            if (rawTokens == null || rawTokens.Count == 0) return "";
            var sb = new StringBuilder(rawTokens.Count * 6);
            for (int i = 0; i < rawTokens.Count; i++)
            {
                string tok = rawTokens[i];
                if (tok == null) continue;
                string norm = tok.Replace("\r", " ").Replace("\n", " ");
                if (norm.Length == 0) continue;

                if (string.IsNullOrWhiteSpace(norm))
                {
                    if (sb.Length > 0 && sb[sb.Length - 1] != ' ')
                        sb.Append(' ');
                }
                else
                {
                    string trimmed = norm.Trim();
                    if (IsThinkingStatusToken(trimmed))
                        continue;
                    // If adjacent word spans have no explicit ' ' span between them, insert a space unless punctuation
                    if (sb.Length > 0 && sb[sb.Length - 1] != ' ')
                    {
                        char first = trimmed[0];
                        bool attachesLeft = first == '.' || first == ',' || first == '?' || first == '!' || first == ':' || first == ';' || first == ')' || first == '”' || first == '\'';
                        if (!attachesLeft)
                            sb.Append(' ');
                    }
                    sb.Append(trimmed);
                }
            }
            return MultiSpace.Replace(sb.ToString(), " ").Trim();
        }
    }

    internal static class NativeWin32
    {
        public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

        [StructLayout(LayoutKind.Sequential)]
        public struct POINT
        {
            public int X;
            public int Y;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct RECT
        {
            public int Left;
            public int Top;
            public int Right;
            public int Bottom;
        }

        [StructLayout(LayoutKind.Sequential)]
        public struct WINDOWPLACEMENT
        {
            public int length;
            public uint flags;
            public uint showCmd;
            public POINT ptMinPosition;
            public POINT ptMaxPosition;
            public RECT rcNormalPosition;
        }

        public const int GWL_EXSTYLE = -20;
        public const long WS_EX_TRANSPARENT = 0x00000020L;
        public const long WS_EX_LAYERED = 0x00080000L;
        public const uint LWA_ALPHA = 0x00000002u;

        public const int SW_SHOWMAXIMIZED = 3;
        public const int SW_SHOWNOACTIVATE = 4;
        public const int SW_MINIMIZE = 6;
        public const uint WPF_RESTORETOMAXIMIZED = 0x0002u;

        public const uint SWP_NOSIZE = 0x0001u;
        public const uint SWP_NOMOVE = 0x0002u;
        public const uint SWP_NOZORDER = 0x0004u;
        public const uint SWP_NOACTIVATE = 0x0010u;
        public const uint SWP_FRAMECHANGED = 0x0020u;
        public static readonly IntPtr HWND_BOTTOM = new IntPtr(1);

        public const uint PROCESS_QUERY_LIMITED_INFORMATION = 0x1000u;
        public const uint STILL_ACTIVE = 259u;

        [DllImport("user32.dll")]
        public static extern bool SetProcessDpiAwarenessContext(IntPtr dpiContext);

        [DllImport("user32.dll")]
        public static extern bool SetProcessDPIAware();

        [DllImport("user32.dll")]
        public static extern bool IsIconic(IntPtr hWnd);

        [DllImport("user32.dll")]
        public static extern bool IsWindow(IntPtr hWnd);

        [DllImport("user32.dll")]
        public static extern bool IsWindowVisible(IntPtr hWnd);

        [DllImport("user32.dll")]
        public static extern IntPtr GetForegroundWindow();

        [DllImport("user32.dll")]
        public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

        [DllImport("user32.dll")]
        public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

        [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW")]
        public static extern IntPtr GetWindowLongPtr(IntPtr hWnd, int nIndex);

        [DllImport("user32.dll", EntryPoint = "SetWindowLongPtrW")]
        public static extern IntPtr SetWindowLongPtr(IntPtr hWnd, int nIndex, IntPtr dwNewLong);

        [DllImport("user32.dll")]
        public static extern bool SetLayeredWindowAttributes(IntPtr hWnd, uint crKey, byte bAlpha, uint dwFlags);

        [DllImport("user32.dll")]
        public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

        [DllImport("user32.dll")]
        public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);

        [DllImport("user32.dll")]
        public static extern bool GetWindowPlacement(IntPtr hWnd, ref WINDOWPLACEMENT lpwndpl);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern IntPtr OpenProcess(uint dwDesiredAccess, bool bInheritHandle, uint dwProcessId);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool CloseHandle(IntPtr hObject);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool GetExitCodeProcess(IntPtr hProcess, out uint lpExitCode);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern bool QueryFullProcessImageNameW(IntPtr hProcess, uint dwFlags, StringBuilder lpExeName, ref uint lpdwSize);
    }

    internal static class VoiceSyncProgram
    {
        private static readonly object OutLock = new object();
        private static readonly uint SelfProcessId = (uint)Process.GetCurrentProcess().Id;
        private static readonly AutoResetEvent AudioWakeUiaEvent = new AutoResetEvent(false);

        private static volatile float LatestMicPeak = 0f;
        private static volatile float LatestAlicePeak = 0f;
        private static volatile bool LatestAliceCaptureActive = false;
        private static volatile bool LatestAliceRenderActive = false;
        private static volatile bool VoiceCardOpen = false;
        private static volatile bool UiaVoiceModeActive = false;
        private static volatile bool VoiceMicMuted = false;
        private static volatile bool ResetWindowProbeRequested = false;
        private static volatile bool ShouldExit = false;

        // Shared timestamps & fallback STT coordination so Tier-3 STT yields immediately whenever UIA or voice_chats JSON streams text
        private static long _lastAuthoritativeYouTicksUtc = 0;
        private static long _lastAuthoritativeAliceTicksUtc = 0;
        private static readonly object SttStateLock = new object();
        private static string _sttFallbackWho = "";
        private static string _sttFallbackText = "";
        private static string _sttFallbackPrevUser = "";
        private static DateTime _sttFallbackUtc = DateTime.MinValue;
        private static int _sttMicInFlight = 0;
        private static int _sttAliceInFlight = 0;

        private static readonly object PidCacheLock = new object();
        private static readonly Dictionary<uint, bool> PidIsAliceCache = new Dictionary<uint, bool>();
        private static DateTime _nextPidPruneUtc = DateTime.UtcNow.AddSeconds(30);

        private static void EmitJson(string jsonLine)
        {
            lock (OutLock)
            {
                try
                {
                    Console.Out.WriteLine(jsonLine);
                    Console.Out.Flush();
                }
                catch
                {
                    ShouldExit = true;
                    SmartBackgroundParker.SignalShutdown();
                }
            }
        }

        private static string EscapeJson(string s)
        {
            if (string.IsNullOrEmpty(s)) return "";
            var sb = new StringBuilder(s.Length + 12);
            foreach (char c in s)
            {
                switch (c)
                {
                    case '\\': sb.Append("\\\\"); break;
                    case '"': sb.Append("\\\""); break;
                    case '\n': sb.Append(" "); break;
                    case '\r': break;
                    case '\t': sb.Append(" "); break;
                    default:
                        if (c >= 32) sb.Append(c);
                        break;
                }
            }
            return sb.ToString().Trim();
        }

        private static bool IsProcessAliveFast(uint pid)
        {
            if (pid == 0) return false;
            IntPtr hProc = NativeWin32.OpenProcess(NativeWin32.PROCESS_QUERY_LIMITED_INFORMATION, false, pid);
            if (hProc == IntPtr.Zero) return false;
            try
            {
                uint code;
                if (NativeWin32.GetExitCodeProcess(hProc, out code))
                    return code == NativeWin32.STILL_ACTIVE;
                return false;
            }
            finally
            {
                NativeWin32.CloseHandle(hProc);
            }
        }

        internal static bool IsAntigravityProcessName(string exeName)
        {
            if (string.IsNullOrEmpty(exeName)) return false;
            string low = exeName.Trim().ToLowerInvariant();
            return low.Contains("antigravity") || low.StartsWith("agy-desktop");
        }

        internal static bool IsVoiceHostProcessName(string exeName)
        {
            if (string.IsNullOrEmpty(exeName)) return false;
            string low = exeName.Trim().ToLowerInvariant();
            if (IsAntigravityProcessName(low)) return true;
            return low == "hermes" || low == "hermes-desktop";
        }

        private static bool IsAntigravityHwnd(IntPtr hWnd)
        {
            if (hWnd == IntPtr.Zero) return false;
            uint pid;
            NativeWin32.GetWindowThreadProcessId(hWnd, out pid);
            if (pid == 0) return false;
            IntPtr hProc = NativeWin32.OpenProcess(NativeWin32.PROCESS_QUERY_LIMITED_INFORMATION, false, pid);
            if (hProc != IntPtr.Zero)
            {
                try
                {
                    var sb = new StringBuilder(512);
                    uint sz = (uint)sb.Capacity;
                    if (NativeWin32.QueryFullProcessImageNameW(hProc, 0, sb, ref sz) && sz > 0)
                    {
                        string exeName = Path.GetFileNameWithoutExtension(sb.ToString()).ToLowerInvariant();
                        return IsAntigravityProcessName(exeName);
                    }
                }
                catch { }
                finally
                {
                    NativeWin32.CloseHandle(hProc);
                }
            }
            return false;
        }

        private static bool CheckIsAlicePidUncached(uint pid)
        {
            if (pid == 0) return false;
            IntPtr hProc = NativeWin32.OpenProcess(NativeWin32.PROCESS_QUERY_LIMITED_INFORMATION, false, pid);
            if (hProc != IntPtr.Zero)
            {
                try
                {
                    var sb = new StringBuilder(512);
                    uint sz = (uint)sb.Capacity;
                    if (NativeWin32.QueryFullProcessImageNameW(hProc, 0, sb, ref sz) && sz > 0)
                    {
                        string exeName = Path.GetFileNameWithoutExtension(sb.ToString()).ToLowerInvariant();
                        return IsVoiceHostProcessName(exeName);
                    }
                }
                catch { }
                finally
                {
                    NativeWin32.CloseHandle(hProc);
                }
            }

            try
            {
                using (Process p = Process.GetProcessById((int)pid))
                {
                    string pn = (p.ProcessName ?? "").ToLowerInvariant();
                    return IsVoiceHostProcessName(pn);
                }
            }
            catch
            {
                return false;
            }
        }

        private static bool IsAliceProcess(uint pid)
        {
            if (pid == 0 || pid == SelfProcessId) return false;
            DateTime now = DateTime.UtcNow;

            lock (PidCacheLock)
            {
                if (now >= _nextPidPruneUtc)
                {
                    _nextPidPruneUtc = now.AddSeconds(30);
                    if (PidIsAliceCache.Count > 0)
                    {
                        var deadPids = new List<uint>();
                        foreach (KeyValuePair<uint, bool> kv in PidIsAliceCache)
                        {
                            if (!IsProcessAliveFast(kv.Key))
                                deadPids.Add(kv.Key);
                        }
                        for (int i = 0; i < deadPids.Count; i++)
                        {
                            PidIsAliceCache.Remove(deadPids[i]);
                        }
                    }
                }

                bool cached;
                if (PidIsAliceCache.TryGetValue(pid, out cached))
                    return cached;
            }

            bool match = CheckIsAlicePidUncached(pid);
            lock (PidCacheLock)
            {
                PidIsAliceCache[pid] = match;
            }
            return match;
        }

        /// <summary>
        /// Inspects per-process CoreAudio sessions (<0.15ms, ZERO IAudioClient stream opened so Windows 11 Mic LED stays 100% OFF!).
        /// AudioSessionStateActive == 1 immediately detects Antigravity Voice Mode even when occluded, minimized, or UIA-blind.
        /// </summary>
        internal static bool ReadAliceEndpointState(
            IAudioSessionManager2 mgr2,
            bool readMeter,
            out bool hasActiveSession,
            out float peakOut)
        {
            hasActiveSession = false;
            peakOut = 0f;
            if (mgr2 == null) return false;
            IAudioSessionEnumerator enumerator = null;
            try
            {
                if (mgr2.GetSessionEnumerator(out enumerator) != 0 || enumerator == null)
                    return false;
                int count;
                if (enumerator.GetCount(out count) != 0)
                    return false;

                float maxPeak = 0f;
                bool anyActive = false;
                for (int i = 0; i < count; i++)
                {
                    IAudioSessionControl ctrl = null;
                    try
                    {
                        if (enumerator.GetSession(i, out ctrl) != 0 || ctrl == null)
                            continue;
                        var ctrl2 = ctrl as IAudioSessionControl2;
                        if (ctrl2 != null)
                        {
                            uint pid;
                            if (ctrl2.GetProcessId(out pid) == 0 && IsAliceProcess(pid))
                            {
                                int st;
                                if (ctrl2.GetState(out st) == 0 && st == 1) // AudioSessionStateActive = 1
                                    anyActive = true;

                                if (readMeter)
                                {
                                    var meter = ctrl as IAudioMeterInformation;
                                    if (meter != null)
                                    {
                                        float pk;
                                        if (meter.GetPeakValue(out pk) == 0 && pk > maxPeak)
                                            maxPeak = pk;
                                    }
                                }
                            }
                        }
                    }
                    finally
                    {
                        ComReleaseHelper.Release(ref ctrl);
                    }
                }
                hasActiveSession = anyActive;
                peakOut = maxPeak;
                return true;
            }
            catch
            {
                return false;
            }
            finally
            {
                ComReleaseHelper.Release(ref enumerator);
            }
        }

        internal static bool AcquireEndpointSessionManager(
            IMMDeviceEnumerator devEnum,
            EDataFlow flow,
            ERole primaryRole,
            ref IMMDevice endpointDev,
            ref IAudioSessionManager2 sessionMgr2)
        {
            ComReleaseHelper.Release(ref sessionMgr2);
            ComReleaseHelper.Release(ref endpointDev);
            if (devEnum == null) return false;
            try
            {
                int hr = devEnum.GetDefaultAudioEndpoint(flow, primaryRole, out endpointDev);
                if ((hr != 0 || endpointDev == null) && primaryRole != ERole.eConsole)
                    hr = devEnum.GetDefaultAudioEndpoint(flow, ERole.eConsole, out endpointDev);

                if (hr == 0 && endpointDev != null)
                {
                    Guid iidMgr2 = typeof(IAudioSessionManager2).GUID;
                    object mgrObj;
                    if (endpointDev.Activate(ref iidMgr2, 0x17, IntPtr.Zero, out mgrObj) == 0 && mgrObj != null)
                    {
                        sessionMgr2 = mgrObj as IAudioSessionManager2;
                        if (sessionMgr2 == null)
                            ComReleaseHelper.Release(ref mgrObj);
                        return sessionMgr2 != null;
                    }
                }
            }
            catch { }
            return false;
        }

        internal static class GeminiAudioSttFallback
        {
            private static string _cachedApiKey = null;
            private static DateTime _nextKeyProbeUtc = DateTime.MinValue;
            private static bool _netConfigured = false;
            private static readonly Regex TextPartRx = new Regex(
                @"""text""\s*:\s*""((?:[^""\\]|\\.)*)""",
                RegexOptions.Compiled);
            private static readonly Regex NoiseHallucinationRx = new Regex(
                @"^(NONE|none|\[.*?\]|\(.*?\)|\.+|,+|-+)$",
                RegexOptions.Compiled);

            public static string ResolveGeminiApiKey()
            {
                DateTime now = DateTime.UtcNow;
                if (!string.IsNullOrEmpty(_cachedApiKey) && now < _nextKeyProbeUtc)
                    return _cachedApiKey;

                _nextKeyProbeUtc = now.AddSeconds(15.0);
                string[] names = new string[] { "GEMINI_API_KEY", "GOOGLE_API_KEY" };
                EnvironmentVariableTarget[] scopes = new EnvironmentVariableTarget[]
                {
                    EnvironmentVariableTarget.Process,
                    EnvironmentVariableTarget.User,
                    EnvironmentVariableTarget.Machine
                };

                for (int n = 0; n < names.Length; n++)
                {
                    for (int s = 0; s < scopes.Length; s++)
                    {
                        try
                        {
                            string val = Environment.GetEnvironmentVariable(names[n], scopes[s]);
                            if (!string.IsNullOrWhiteSpace(val))
                            {
                                _cachedApiKey = val.Trim();
                                return _cachedApiKey;
                            }
                        }
                        catch { }
                    }
                }
                _cachedApiKey = "";
                return "";
            }

            private static void EnsureNetConfigured()
            {
                if (_netConfigured) return;
                _netConfigured = true;
                try
                {
                    ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
                    ServicePointManager.Expect100Continue = false;
                    ServicePointManager.DefaultConnectionLimit = 8;
                }
                catch { }
            }

            private static byte[] BuildWav16kMonoBytes(short[] samples, int count)
            {
                int dataBytes = count * 2;
                using (var ms = new MemoryStream(44 + dataBytes))
                using (var bw = new BinaryWriter(ms))
                {
                    bw.Write(Encoding.ASCII.GetBytes("RIFF"));
                    bw.Write(36 + dataBytes);
                    bw.Write(Encoding.ASCII.GetBytes("WAVEfmt "));
                    bw.Write(16);
                    bw.Write((ushort)1);
                    bw.Write((ushort)1);
                    bw.Write(16000);
                    bw.Write(32000);
                    bw.Write((ushort)2);
                    bw.Write((ushort)16);
                    bw.Write(Encoding.ASCII.GetBytes("data"));
                    bw.Write(dataBytes);
                    for (int i = 0; i < count; i++)
                        bw.Write(samples[i]);
                    bw.Flush();
                    return ms.ToArray();
                }
            }

            private static string UnescapeGeminiJsonText(string raw)
            {
                if (string.IsNullOrEmpty(raw)) return "";
                return raw.Replace("\\n", " ")
                          .Replace("\\r", "")
                          .Replace("\\t", " ")
                          .Replace("\\\"", "\"")
                          .Replace("\\\\", "\\")
                          .Trim();
            }

            public static void DispatchTranscribeAsync(string who, short[] pcm16k, int sampleCount, DateTime utteranceStartUtc)
            {
                if (pcm16k == null || sampleCount < 5600) return; // >= 0.35s
                string apiKey = ResolveGeminiApiKey();
                if (string.IsNullOrEmpty(apiKey)) return;

                if (who == "you")
                {
                    if (Interlocked.CompareExchange(ref _sttMicInFlight, 1, 0) != 0) return;
                }
                else
                {
                    if (Interlocked.CompareExchange(ref _sttAliceInFlight, 1, 0) != 0) return;
                }

                ThreadPool.QueueUserWorkItem(_ =>
                {
                    try
                    {
                        EnsureNetConfigured();
                        byte[] wavBytes = BuildWav16kMonoBytes(pcm16k, sampleCount);
                        string b64 = Convert.ToBase64String(wavBytes);
                        string body =
                            "{\"contents\":[{\"parts\":[" +
                            "{\"text\":\"Transcribe the spoken speech verbatim in its original language (Indonesian or English). Output ONLY the exact spoken words with no labels, no quotes, and no commentary. If silence or non-speech noise, output NONE.\"}," +
                            "{\"inline_data\":{\"mime_type\":\"audio/wav\",\"data\":\"" + b64 + "\"}}" +
                            "]}],\"generationConfig\":{\"temperature\":0.0,\"maxOutputTokens\":96,\"thinkingConfig\":{\"thinkingBudget\":0}}}";

                        string url = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-lite:generateContent";
                        var req = (HttpWebRequest)WebRequest.Create(url);
                        req.Method = "POST";
                        req.ContentType = "application/json; charset=utf-8";
                        req.Headers["x-goog-api-key"] = apiKey;
                        req.Proxy = null; // Bypass Windows WPAD auto-proxy 8s stall
                        req.Timeout = 4500;
                        req.ReadWriteTimeout = 4500;
                        req.KeepAlive = true;

                        // Force IPv4 binding so broken Windows IPv6 routes never stall TCP SYN for 5s
                        req.ServicePoint.BindIPEndPointDelegate = (servicePoint, remoteEndPoint, retryCount) =>
                        {
                            if (remoteEndPoint != null && remoteEndPoint.AddressFamily == AddressFamily.InterNetwork)
                                return new IPEndPoint(IPAddress.Any, 0);
                            return null;
                        };

                        byte[] bodyBytes = Encoding.UTF8.GetBytes(body);
                        req.ContentLength = bodyBytes.Length;
                        using (Stream reqStream = req.GetRequestStream())
                        {
                            reqStream.Write(bodyBytes, 0, bodyBytes.Length);
                        }

                        string respJson;
                        using (var resp = (HttpWebResponse)req.GetResponse())
                        using (var sr = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                        {
                            respJson = sr.ReadToEnd();
                        }

                        Match m = TextPartRx.Match(respJson ?? "");
                        if (!m.Success) return;
                        string clean = UnescapeGeminiJsonText(m.Groups[1].Value);
                        if (string.IsNullOrWhiteSpace(clean) || NoiseHallucinationRx.IsMatch(clean))
                            return;

                        // Yield if UIA or voice_chats JSON already delivered authoritative text after this utterance started
                        long authTicks = (who == "you")
                            ? Interlocked.Read(ref _lastAuthoritativeYouTicksUtc)
                            : Interlocked.Read(ref _lastAuthoritativeAliceTicksUtc);
                        if (authTicks > 0 && new DateTime(authTicks, DateTimeKind.Utc) >= utteranceStartUtc)
                            return;

                        if (!VoiceCardOpen && !LatestAliceCaptureActive && !LatestAliceRenderActive)
                            return;

                        lock (SttStateLock)
                        {
                            if (who == "alice" && _sttFallbackWho == "you" && !string.IsNullOrWhiteSpace(_sttFallbackText))
                                _sttFallbackPrevUser = _sttFallbackText;
                            _sttFallbackWho = who;
                            _sttFallbackText = clean;
                            _sttFallbackUtc = DateTime.UtcNow;
                        }
                        AudioWakeUiaEvent.Set();
                    }
                    catch { }
                    finally
                    {
                        if (who == "you") Interlocked.Exchange(ref _sttMicInFlight, 0);
                        else Interlocked.Exchange(ref _sttAliceInFlight, 0);
                    }
                });
            }
        }

        private static void RunWasapiAudioLoop()
        {
            IMMDeviceEnumerator devEnum = null;
            IMMDevice renderDev = null;
            IMMDevice captureSessionDev = null;
            IMMDevice captureStreamDev = null;
            IAudioSessionManager2 renderSessionMgr2 = null;
            IAudioSessionManager2 captureSessionMgr2 = null;
            IAudioMeterInformation micMeter = null;
            var micBands = new SharedBandAnalyzer();
            var loopBands = new SharedBandAnalyzer();
            bool micCaptureOpen = false;
            bool prevCaptureActive = false;
            bool prevRenderActive = false;
            DateTime nextRenderCheckUtc = DateTime.UtcNow.AddSeconds(5);
            DateTime nextCaptureCheckUtc = DateTime.UtcNow.AddSeconds(5);

            // Rolling 16kHz mono PCM utterance buffers for zero-disk Tier-3 STT fallback (used ONLY if UIA & voice_chats have no text)
            var micPcmBuf = new List<short>(32000);
            var alicePcmBuf = new List<short>(32000);
            var framePcmScratch = new List<short>(2048);
            DateTime micSpeechStartUtc = DateTime.MinValue;
            DateTime micLastVoiceUtc = DateTime.MinValue;
            DateTime micLastDispatchUtc = DateTime.MinValue;
            DateTime aliceSpeechStartUtc = DateTime.MinValue;
            DateTime aliceLastVoiceUtc = DateTime.MinValue;
            DateTime aliceLastDispatchUtc = DateTime.MinValue;

            try
            {
                devEnum = (IMMDeviceEnumerator)(new MMDeviceEnumeratorComObject());
                AcquireEndpointSessionManager(devEnum, EDataFlow.eRender, ERole.eConsole, ref renderDev, ref renderSessionMgr2);
                // Session manager metadata ONLY (zero IAudioClient capture stream opened -> Windows 11 Mic LED stays 100% OFF at idle!)
                AcquireEndpointSessionManager(devEnum, EDataFlow.eCapture, ERole.eCommunications, ref captureSessionDev, ref captureSessionMgr2);
            }
            catch { }

            int quietTicks = 8; // Start quiet so we don't spin or open loopback until active
            while (!ShouldExit)
            {
                bool aliceCaptureActive = false;
                bool aliceRenderActive = false;
                bool isVoiceOpen = VoiceCardOpen;
                float alicePk = 0f;
                float dummyCapPk;

                try
                {
                    DateTime nowUtc = DateTime.UtcNow;

                    // 1. Check Antigravity's own CoreAudio capture & render session state (<0.15ms, 100% immune to UIA/DOM blindness)
                    if (captureSessionMgr2 == null || !ReadAliceEndpointState(captureSessionMgr2, false, out aliceCaptureActive, out dummyCapPk))
                    {
                        if (nowUtc >= nextCaptureCheckUtc)
                        {
                            AcquireEndpointSessionManager(devEnum, EDataFlow.eCapture, ERole.eCommunications, ref captureSessionDev, ref captureSessionMgr2);
                            if (captureSessionMgr2 != null)
                                ReadAliceEndpointState(captureSessionMgr2, false, out aliceCaptureActive, out dummyCapPk);
                            nextCaptureCheckUtc = nowUtc.AddSeconds(4);
                        }
                    }

                    if (renderSessionMgr2 == null || !ReadAliceEndpointState(renderSessionMgr2, true, out aliceRenderActive, out alicePk))
                    {
                        if (nowUtc >= nextRenderCheckUtc)
                        {
                            loopBands.StopAndRelease();
                            AcquireEndpointSessionManager(devEnum, EDataFlow.eRender, ERole.eConsole, ref renderDev, ref renderSessionMgr2);
                            if (renderSessionMgr2 != null)
                                ReadAliceEndpointState(renderSessionMgr2, true, out aliceRenderActive, out alicePk);
                            nextRenderCheckUtc = nowUtc.AddSeconds(4);
                        }
                    }

                    LatestAliceCaptureActive = aliceCaptureActive;
                    LatestAliceRenderActive = aliceRenderActive || alicePk > 0.005f;

                    if ((aliceCaptureActive && !prevCaptureActive) || (LatestAliceRenderActive && !prevRenderActive))
                    {
                        ResetWindowProbeRequested = true;
                        AudioWakeUiaEvent.Set();
                    }
                    else if (!aliceCaptureActive && prevCaptureActive)
                    {
                        AudioWakeUiaEvent.Set();
                    }
                    prevCaptureActive = aliceCaptureActive;
                    prevRenderActive = LatestAliceRenderActive;

                    isVoiceOpen = VoiceCardOpen || aliceCaptureActive;
                    // CRITICAL: Open Spacedive's own mic analyzer ONLY while UIA Voice Mode or Antigravity's capture session is active & unmuted!
                    bool wantMicCapture = (UiaVoiceModeActive || aliceCaptureActive) && !VoiceMicMuted;

                    // 2. Dynamic On-Demand Microphone Capture: keeps Windows 11 Taskbar Mic LED 100% OFF when idle
                    if (wantMicCapture && !micCaptureOpen)
                    {
                        if (devEnum != null)
                        {
                            if (devEnum.GetDefaultAudioEndpoint(EDataFlow.eCapture, ERole.eCommunications, out captureStreamDev) != 0 || captureStreamDev == null)
                                devEnum.GetDefaultAudioEndpoint(EDataFlow.eCapture, ERole.eConsole, out captureStreamDev);
                            if (captureStreamDev != null)
                            {
                                Guid iidMeter = typeof(IAudioMeterInformation).GUID;
                                object mObj;
                                if (captureStreamDev.Activate(ref iidMeter, 0x17, IntPtr.Zero, out mObj) == 0 && mObj != null)
                                {
                                    micMeter = mObj as IAudioMeterInformation;
                                    if (micMeter == null)
                                        ComReleaseHelper.Release(ref mObj);
                                }
                                micBands.Init(captureStreamDev, false);
                                micCaptureOpen = true;
                            }
                        }
                    }
                    else if (!wantMicCapture && micCaptureOpen)
                    {
                        micBands.StopAndRelease();
                        ComReleaseHelper.Release(ref micMeter);
                        ComReleaseHelper.Release(ref captureStreamDev);
                        micCaptureOpen = false;
                        LatestMicPeak = 0f;
                        micPcmBuf.Clear();
                        micSpeechStartUtc = DateTime.MinValue;
                    }

                    // 3. Only run render loopback 3-band EQ analyzer while Voice Mode is open or Alice is audible
                    bool wantLoopBands = isVoiceOpen || alicePk > 0.004f || quietTicks < 8;
                    framePcmScratch.Clear();
                    if (wantLoopBands)
                    {
                        if (!loopBands.IsActive && renderDev != null)
                            loopBands.Init(renderDev, true);
                        if (loopBands.IsActive && !loopBands.DrainAndMeasure(isVoiceOpen ? framePcmScratch : null))
                        {
                            AcquireEndpointSessionManager(devEnum, EDataFlow.eRender, ERole.eConsole, ref renderDev, ref renderSessionMgr2);
                        }
                    }
                    else if (loopBands.IsActive)
                    {
                        loopBands.StopAndRelease();
                        alicePcmBuf.Clear();
                        aliceSpeechStartUtc = DateTime.MinValue;
                    }

                    // Collect Alice loopback PCM strictly when Antigravity's own per-process session meter is speaking
                    if (isVoiceOpen && framePcmScratch.Count > 0)
                    {
                        if (alicePk > 0.009f)
                        {
                            if (aliceSpeechStartUtc == DateTime.MinValue)
                            {
                                aliceSpeechStartUtc = nowUtc;
                                aliceLastDispatchUtc = nowUtc;
                                alicePcmBuf.Clear();
                            }
                            aliceLastVoiceUtc = nowUtc;
                            if (alicePcmBuf.Count + framePcmScratch.Count <= 96000)
                                alicePcmBuf.AddRange(framePcmScratch);
                        }
                        else if (aliceSpeechStartUtc != DateTime.MinValue)
                        {
                            double quietSec = (nowUtc - aliceLastVoiceUtc).TotalSeconds;
                            if (quietSec <= 0.38 && alicePcmBuf.Count + framePcmScratch.Count <= 96000)
                                alicePcmBuf.AddRange(framePcmScratch);

                            if (quietSec >= 0.36)
                            {
                                if (alicePcmBuf.Count >= 7200)
                                {
                                    long authAlice = Interlocked.Read(ref _lastAuthoritativeAliceTicksUtc);
                                    if (authAlice == 0 || new DateTime(authAlice, DateTimeKind.Utc) < aliceSpeechStartUtc)
                                    {
                                        short[] snap = alicePcmBuf.ToArray();
                                        GeminiAudioSttFallback.DispatchTranscribeAsync("alice", snap, snap.Length, aliceSpeechStartUtc);
                                    }
                                }
                                alicePcmBuf.Clear();
                                aliceSpeechStartUtc = DateTime.MinValue;
                            }
                        }

                        if (aliceSpeechStartUtc != DateTime.MinValue &&
                            alicePcmBuf.Count >= 24000 &&
                            (nowUtc - aliceLastDispatchUtc).TotalSeconds >= 1.85)
                        {
                            long authAlice = Interlocked.Read(ref _lastAuthoritativeAliceTicksUtc);
                            if (authAlice == 0 || new DateTime(authAlice, DateTimeKind.Utc) < aliceSpeechStartUtc)
                            {
                                aliceLastDispatchUtc = nowUtc;
                                short[] snap = alicePcmBuf.ToArray();
                                GeminiAudioSttFallback.DispatchTranscribeAsync("alice", snap, snap.Length, aliceSpeechStartUtc);
                            }
                        }
                    }
                    else if (!isVoiceOpen && alicePcmBuf.Count > 0)
                    {
                        alicePcmBuf.Clear();
                        aliceSpeechStartUtc = DateTime.MinValue;
                    }

                    float micPk = 0f;
                    framePcmScratch.Clear();
                    if (wantMicCapture && micCaptureOpen)
                    {
                        if (!micBands.DrainAndMeasure(framePcmScratch))
                        {
                            // Mic endpoint invalidated (headset hot-swap); release so next tick re-acquires cleanly
                            micBands.StopAndRelease();
                            ComReleaseHelper.Release(ref micMeter);
                            ComReleaseHelper.Release(ref captureStreamDev);
                            micCaptureOpen = false;
                        }
                        else
                        {
                            micPk = micBands.Rms;
                            if (micMeter != null)
                            {
                                float hwMic;
                                if (micMeter.GetPeakValue(out hwMic) == 0 && hwMic > micPk)
                                    micPk = hwMic;
                            }
                        }
                    }

                    float gatedMic = wantMicCapture ? micPk : 0f;
                    LatestMicPeak = gatedMic;
                    LatestAlicePeak = alicePk;

                    // Collect User Mic PCM for Tier-3 STT fallback (yields automatically if UIA or voice_chats JSON streams text)
                    if (wantMicCapture && framePcmScratch.Count > 0)
                    {
                        if (gatedMic > 0.018f && alicePk < 0.008f)
                        {
                            if (micSpeechStartUtc == DateTime.MinValue)
                            {
                                micSpeechStartUtc = nowUtc;
                                micLastDispatchUtc = nowUtc;
                                micPcmBuf.Clear();
                            }
                            micLastVoiceUtc = nowUtc;
                            if (micPcmBuf.Count + framePcmScratch.Count <= 96000)
                                micPcmBuf.AddRange(framePcmScratch);
                        }
                        else if (micSpeechStartUtc != DateTime.MinValue)
                        {
                            double quietSec = (nowUtc - micLastVoiceUtc).TotalSeconds;
                            if (quietSec <= 0.36 && micPcmBuf.Count + framePcmScratch.Count <= 96000)
                                micPcmBuf.AddRange(framePcmScratch);

                            if (quietSec >= 0.34)
                            {
                                if (micPcmBuf.Count >= 6720)
                                {
                                    long authYou = Interlocked.Read(ref _lastAuthoritativeYouTicksUtc);
                                    if (authYou == 0 || new DateTime(authYou, DateTimeKind.Utc) < micSpeechStartUtc)
                                    {
                                        short[] snap = micPcmBuf.ToArray();
                                        GeminiAudioSttFallback.DispatchTranscribeAsync("you", snap, snap.Length, micSpeechStartUtc);
                                    }
                                }
                                micPcmBuf.Clear();
                                micSpeechStartUtc = DateTime.MinValue;
                            }
                        }

                        if (micSpeechStartUtc != DateTime.MinValue &&
                            micPcmBuf.Count >= 22400 &&
                            (nowUtc - micLastDispatchUtc).TotalSeconds >= 1.65)
                        {
                            long authYou = Interlocked.Read(ref _lastAuthoritativeYouTicksUtc);
                            if (authYou == 0 || new DateTime(authYou, DateTimeKind.Utc) < micSpeechStartUtc)
                            {
                                micLastDispatchUtc = nowUtc;
                                short[] snap = micPcmBuf.ToArray();
                                GeminiAudioSttFallback.DispatchTranscribeAsync("you", snap, snap.Length, micSpeechStartUtc);
                            }
                        }
                    }

                    float b0 = 0f, b1 = 0f, b2 = 0f;
                    if (alicePk > 0.006f)
                    {
                        float scale = Math.Min(1.6f, Math.Max(0.45f, alicePk * 2.2f));
                        b0 = Math.Min(1f, Math.Max(alicePk * 0.85f, loopBands.BandLow * scale));
                        b1 = Math.Min(1f, Math.Max(alicePk * 0.95f, loopBands.BandMid * scale));
                        b2 = Math.Min(1f, Math.Max(alicePk * 0.65f, loopBands.BandHigh * scale));
                    }
                    else if (gatedMic > 0.010f)
                    {
                        b0 = Math.Min(1f, micBands.BandLow * 1.3f);
                        b1 = Math.Min(1f, micBands.BandMid * 1.3f);
                        b2 = Math.Min(1f, micBands.BandHigh * 1.3f);
                    }

                    bool hasSignal = isVoiceOpen || alicePk > 0.005f;
                    if (hasSignal || quietTicks < 8)
                    {
                        if (!hasSignal) quietTicks++;
                        else quietTicks = 0;

                        string line = string.Format(
                            CultureInfo.InvariantCulture,
                            "{{\"ev\":\"audio\",\"voiceOpen\":{0},\"mic\":{1:F3},\"alice\":{2:F3},\"bands\":[{3:F3},{4:F3},{5:F3}]}}",
                            isVoiceOpen ? "true" : "false",
                            gatedMic,
                            alicePk,
                            b0, b1, b2
                        );
                        EmitJson(line);
                    }
                }
                catch { }

                // Throttle idle session check to ~5.5 Hz (180ms) when inactive; 22ms (45 Hz) when active
                Thread.Sleep((isVoiceOpen || alicePk > 0.005f) ? 22 : 180);
            }

            micBands.Dispose();
            loopBands.Dispose();
            ComReleaseHelper.Release(ref micMeter);
            ComReleaseHelper.Release(ref captureStreamDev);
            ComReleaseHelper.Release(ref captureSessionMgr2);
            ComReleaseHelper.Release(ref captureSessionDev);
            ComReleaseHelper.Release(ref renderSessionMgr2);
            ComReleaseHelper.Release(ref renderDev);
            ComReleaseHelper.Release(ref devEnum);
        }

        /// <summary>
        /// Directly locates the live Voice Mode group inside an Antigravity window at ANY DOM depth
        /// (immune to Anc[7]/Anc[8] wrapper changes, split panes, Swarm panes, and dynamic composer names).
        /// </summary>
        private static AutomationElement FindVoiceModeGroupInWindow(
            AutomationElement agyWin,
            CacheRequest basicCache,
            bool allowCallbarButtonFallback)
        {
            if (agyWin == null) return null;
            try
            {
                Condition directVoiceCond = new OrCondition(
                    new PropertyCondition(AutomationElement.NameProperty, "Voice mode"),
                    new PropertyCondition(AutomationElement.NameProperty, "Voice Mode"),
                    new PropertyCondition(AutomationElement.NameProperty, "Voice chat"),
                    new PropertyCondition(AutomationElement.NameProperty, "Voice Chat")
                );

                AutomationElement voiceEl;
                using (basicCache.Activate())
                {
                    voiceEl = agyWin.FindFirst(TreeScope.Descendants, directVoiceCond);
                }
                if (voiceEl != null)
                    return voiceEl;

                if (!allowCallbarButtonFallback)
                    return null;

                // Fallback: locate via active callbar mic mute/unmute or voice hang-up buttons (Antigravity + Hermes Desktop)
                Condition callbarBtnCond = new AndCondition(
                    new PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Button),
                    new OrCondition(
                        new PropertyCondition(AutomationElement.NameProperty, "Mute mic"),
                        new PropertyCondition(AutomationElement.NameProperty, "Unmute mic"),
                        new PropertyCondition(AutomationElement.NameProperty, "Mute microphone"),
                        new PropertyCondition(AutomationElement.NameProperty, "Unmute microphone"),
                        new PropertyCondition(AutomationElement.NameProperty, "End voice mode"),
                        new PropertyCondition(AutomationElement.NameProperty, "Leave voice mode"),
                        new PropertyCondition(AutomationElement.NameProperty, "End voice chat"),
                        new PropertyCondition(AutomationElement.NameProperty, "Stop voice chat"),
                        new PropertyCondition(AutomationElement.NameProperty, "Stop dictation")
                    )
                );

                AutomationElement btnAnchor;
                using (basicCache.Activate())
                {
                    btnAnchor = agyWin.FindFirst(TreeScope.Descendants, callbarBtnCond);
                }
                if (btnAnchor == null)
                    return null;

                TreeWalker rw = TreeWalker.RawViewWalker;
                AutomationElement cur = btnAnchor;
                AutomationElement callbarParent = null;
                for (int d = 0; d <= 6 && cur != null; d++)
                {
                    string nm = "";
                    string cls = "";
                    try
                    {
                        nm = cur.Cached.Name ?? "";
                        cls = cur.Cached.ClassName ?? "";
                    }
                    catch
                    {
                        try
                        {
                            nm = cur.Current.Name ?? "";
                            cls = cur.Current.ClassName ?? "";
                        }
                        catch { }
                    }

                    if (nm.IndexOf("Voice mode", StringComparison.OrdinalIgnoreCase) >= 0)
                        return cur;
                    if (cls.IndexOf("callbar", StringComparison.OrdinalIgnoreCase) >= 0)
                    {
                        AutomationElement p = rw.GetParent(cur, basicCache);
                        if (p != null) callbarParent = p;
                    }
                    cur = rw.GetParent(cur, basicCache);
                }
                return callbarParent;
            }
            catch
            {
                return null;
            }
        }

        /// <summary>
        /// Keeps Antigravity's Chromium renderer & Windows UIA Voice Mode DOM streaming live at 60+ FPS
        /// when the user minimizes Antigravity during an active Voice Mode call.
        /// Parked on a ManualResetEvent (0.0% idle CPU) whenever _parkedHwnd == IntPtr.Zero.
        /// </summary>
        private static class SmartBackgroundParker
        {
            private static readonly object ParkLock = new object();
            private static readonly ManualResetEvent ParkWakeEvent = new ManualResetEvent(false);
            private static IntPtr _parkedHwnd = IntPtr.Zero;
            private static long _origExStyle = 0;
            private static bool _wasMaximized = false;
            private static DateTime _parkedAtUtc = DateTime.MinValue;

            public static bool IsParked
            {
                get { lock (ParkLock) { return _parkedHwnd != IntPtr.Zero; } }
            }

            public static IntPtr ParkedHwnd
            {
                get { lock (ParkLock) { return _parkedHwnd; } }
            }

            public static void SignalShutdown()
            {
                try { ParkWakeEvent.Set(); } catch { }
            }

            public static void RecoverOrphanedAliceWindows()
            {
                try
                {
                    NativeWin32.EnumWindows((hWnd, lParam) =>
                    {
                        try
                        {
                            uint pid;
                            NativeWin32.GetWindowThreadProcessId(hWnd, out pid);
                            if (pid != 0 && IsAliceProcess(pid))
                            {
                                long ex = NativeWin32.GetWindowLongPtr(hWnd, NativeWin32.GWL_EXSTYLE).ToInt64();
                                if ((ex & NativeWin32.WS_EX_TRANSPARENT) != 0)
                                {
                                    NativeWin32.SetLayeredWindowAttributes(hWnd, 0, 255, NativeWin32.LWA_ALPHA);
                                    long cleanEx = ex & ~(NativeWin32.WS_EX_TRANSPARENT | NativeWin32.WS_EX_LAYERED);
                                    NativeWin32.SetWindowLongPtr(hWnd, NativeWin32.GWL_EXSTYLE, new IntPtr(cleanEx));
                                    NativeWin32.SetWindowPos(
                                        hWnd, IntPtr.Zero, 0, 0, 0, 0,
                                        NativeWin32.SWP_NOMOVE | NativeWin32.SWP_NOSIZE | NativeWin32.SWP_NOZORDER | NativeWin32.SWP_NOACTIVATE | NativeWin32.SWP_FRAMECHANGED);
                                }
                            }
                        }
                        catch { }
                        return true;
                    }, IntPtr.Zero);
                }
                catch { }
            }

            public static bool TryParkMinimizedWindow(IntPtr agyHwnd, bool wasMaximizedHint)
            {
                if (agyHwnd == IntPtr.Zero || !NativeWin32.IsWindow(agyHwnd) || !NativeWin32.IsIconic(agyHwnd))
                    return false;
                // Only park Antigravity windows; never alter Hermes Desktop minimize behavior
                if (!IsAntigravityHwnd(agyHwnd))
                    return false;

                // Allow Windows 11 minimize transition to finish shifting foreground focus away first
                Thread.Sleep(110);

                lock (ParkLock)
                {
                    if (_parkedHwnd != IntPtr.Zero)
                        return _parkedHwnd == agyHwnd;
                    if (!NativeWin32.IsWindow(agyHwnd) || !NativeWin32.IsIconic(agyHwnd))
                        return false;
                    if (NativeWin32.GetForegroundWindow() == agyHwnd)
                        return false;

                    var wp = new NativeWin32.WINDOWPLACEMENT();
                    wp.length = Marshal.SizeOf(typeof(NativeWin32.WINDOWPLACEMENT));
                    bool gotWp = NativeWin32.GetWindowPlacement(agyHwnd, ref wp);
                    bool wasMax = wasMaximizedHint || (gotWp && (wp.flags & NativeWin32.WPF_RESTORETOMAXIMIZED) != 0);

                    long rawEx = NativeWin32.GetWindowLongPtr(agyHwnd, NativeWin32.GWL_EXSTYLE).ToInt64();
                    long cleanOrigEx = rawEx & ~(NativeWin32.WS_EX_TRANSPARENT | NativeWin32.WS_EX_LAYERED);
                    long parkedEx = cleanOrigEx | NativeWin32.WS_EX_LAYERED | NativeWin32.WS_EX_TRANSPARENT;

                    NativeWin32.SetWindowLongPtr(agyHwnd, NativeWin32.GWL_EXSTYLE, new IntPtr(parkedEx));
                    NativeWin32.SetLayeredWindowAttributes(agyHwnd, 0, 1, NativeWin32.LWA_ALPHA);
                    NativeWin32.ShowWindow(agyHwnd, NativeWin32.SW_SHOWNOACTIVATE);
                    NativeWin32.SetWindowPos(
                        agyHwnd,
                        NativeWin32.HWND_BOTTOM,
                        0, 0, 0, 0,
                        NativeWin32.SWP_NOMOVE | NativeWin32.SWP_NOSIZE | NativeWin32.SWP_NOACTIVATE | NativeWin32.SWP_FRAMECHANGED);

                    _parkedHwnd = agyHwnd;
                    _origExStyle = cleanOrigEx;
                    _wasMaximized = wasMax;
                    _parkedAtUtc = DateTime.UtcNow;
                    if (!ShouldExit)
                        ParkWakeEvent.Set();

                    EmitJson(string.Format(
                        CultureInfo.InvariantCulture,
                        "{{\"ev\":\"agy_park\",\"parked\":true,\"hwnd\":{0},\"origEx\":{1}}}",
                        agyHwnd.ToInt64(),
                        (uint)(cleanOrigEx & 0xFFFFFFFFL)));
                    return true;
                }
            }

            public static void Unpark(bool restoreVisibleToUser, bool reMinimize)
            {
                IntPtr h;
                long origEx;
                bool wasMax;

                lock (ParkLock)
                {
                    if (_parkedHwnd == IntPtr.Zero)
                    {
                        if (!ShouldExit)
                            ParkWakeEvent.Reset();
                        return;
                    }
                    h = _parkedHwnd;
                    origEx = _origExStyle;
                    wasMax = _wasMaximized;
                    _parkedHwnd = IntPtr.Zero;
                    _origExStyle = 0;
                    _wasMaximized = false;
                    if (!ShouldExit)
                        ParkWakeEvent.Reset();
                }

                try
                {
                    if (NativeWin32.IsWindow(h))
                    {
                        NativeWin32.SetLayeredWindowAttributes(h, 0, 255, NativeWin32.LWA_ALPHA);
                        NativeWin32.SetWindowLongPtr(h, NativeWin32.GWL_EXSTYLE, new IntPtr(origEx));
                        NativeWin32.SetWindowPos(
                            h, IntPtr.Zero, 0, 0, 0, 0,
                            NativeWin32.SWP_NOMOVE | NativeWin32.SWP_NOSIZE | NativeWin32.SWP_NOZORDER | NativeWin32.SWP_NOACTIVATE | NativeWin32.SWP_FRAMECHANGED);

                        if (restoreVisibleToUser)
                        {
                            if (wasMax)
                                NativeWin32.ShowWindow(h, NativeWin32.SW_SHOWMAXIMIZED);
                            else
                                NativeWin32.SetWindowPos(
                                    h, IntPtr.Zero, 0, 0, 0, 0,
                                    NativeWin32.SWP_NOMOVE | NativeWin32.SWP_NOSIZE | NativeWin32.SWP_NOZORDER | NativeWin32.SWP_NOACTIVATE | NativeWin32.SWP_FRAMECHANGED);
                        }
                        else if (reMinimize)
                        {
                            NativeWin32.ShowWindow(h, NativeWin32.SW_MINIMIZE);
                        }
                    }
                }
                catch { }

                EmitJson("{\"ev\":\"agy_park\",\"parked\":false}");
            }

            public static void RunFastWatchLoop()
            {
                while (!ShouldExit)
                {
                    // Completely sleep on kernel event (0% CPU) whenever no window is parked!
                    ParkWakeEvent.WaitOne();
                    if (ShouldExit) break;

                    try
                    {
                        IntPtr h = ParkedHwnd;
                        if (h == IntPtr.Zero)
                            continue;

                        if (!NativeWin32.IsWindow(h))
                        {
                            Unpark(false, false);
                            continue;
                        }

                        double ageMs;
                        lock (ParkLock) { ageMs = (DateTime.UtcNow - _parkedAtUtc).TotalMilliseconds; }
                        if (ageMs > 220.0)
                        {
                            // If user clicked Antigravity on Taskbar or selected it via Alt+Tab, restore immediately!
                            if (NativeWin32.GetForegroundWindow() == h)
                            {
                                Unpark(true, false);
                                continue;
                            }
                            else if (!NativeWin32.IsIconic(h))
                            {
                                // Keep parked window tucked at HWND_BOTTOM so it stays out of Z-order
                                NativeWin32.SetWindowPos(
                                    h,
                                    NativeWin32.HWND_BOTTOM,
                                    0, 0, 0, 0,
                                    NativeWin32.SWP_NOMOVE | NativeWin32.SWP_NOSIZE | NativeWin32.SWP_NOACTIVATE);
                            }
                        }
                    }
                    catch { }

                    Thread.Sleep(25);
                }
            }
        }

        /// <summary>
        /// Event-driven FileSystemWatcher + atomic-rename-safe checker over ~/.gemini/antigravity/voice_chats/*.json
        /// (completely eliminating the 545-directory brain/ NTFS scan storm; falls back softly if folder is absent).
        /// </summary>
        internal static class TranscriptFallback
        {
            private static readonly object WatcherLock = new object();
            private static FileSystemWatcher _vcWatcher = null;
            private static DateTime _nextDirProbeUtc = DateTime.MinValue;
            private static DateTime _nextNewestPollUtc = DateTime.MinValue;
            private static string _voiceChatsDir = null;
            private static string _latestVoiceChatPath = null;
            private static int _vcDirtyGen = 0;
            private static int _vcProcessedGen = -1;
            private static string _lastReadPath = null;
            private static DateTime _lastReadWriteUtc = DateTime.MinValue;
            private static long _lastReadLength = -1;

            private static bool _cachedHasOpenSession = false;
            private static string _cachedWho = "alice";
            private static string _cachedText = "";
            private static string _cachedPrevUser = "";
            private static DateTime _cachedSourceUtc = DateTime.MinValue;

            private static readonly Regex JsonObjRx = new Regex(
                @"\{[^{}]*\}",
                RegexOptions.Compiled);
            private static readonly Regex RoleFieldRx = new Regex(
                @"""role""\s*:\s*""(ROLE_USER|ROLE_VOICE|ROLE_HANDOFF)""",
                RegexOptions.Compiled);
            private static readonly Regex TextFieldRx = new Regex(
                @"""text""\s*:\s*""((?:[^""\\]|\\.)*)""",
                RegexOptions.Compiled);
            private static readonly Regex HermesActiveRx = new Regex(
                @"""active""\s*:\s*(true|false)",
                RegexOptions.Compiled | RegexOptions.IgnoreCase);
            private static readonly Regex HermesWhoRx = new Regex(
                @"""who""\s*:\s*""(you|alice|user|hermes|assistant)""",
                RegexOptions.Compiled | RegexOptions.IgnoreCase);
            private static readonly Regex HermesPrevUserRx = new Regex(
                @"""prevUser""\s*:\s*""((?:[^""\\]|\\.)*)""",
                RegexOptions.Compiled);

            private static readonly string HermesVoiceStatePath = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),
                ".spacedive", "hermes-voice.json");
            private static DateTime _lastHermesReadUtc = DateTime.MinValue;
            private static long _lastHermesReadLen = -1;
            private static bool _hermesHasOpen = false;
            private static string _hermesWho = "alice";
            private static string _hermesText = "";
            private static string _hermesPrevUser = "";
            private static DateTime _hermesSourceUtc = DateTime.MinValue;

            public static bool ParseHermesVoiceJson(string json, out bool active, out string who, out string text, out string prevUser)
            {
                active = false;
                who = "alice";
                text = "";
                prevUser = "";
                if (string.IsNullOrWhiteSpace(json)) return false;
                Match aMatch = HermesActiveRx.Match(json);
                if (!aMatch.Success || !aMatch.Groups[1].Value.Equals("true", StringComparison.OrdinalIgnoreCase))
                    return false;
                active = true;
                Match wMatch = HermesWhoRx.Match(json);
                if (wMatch.Success)
                {
                    string rw = wMatch.Groups[1].Value.ToLowerInvariant();
                    who = (rw == "you" || rw == "user") ? "you" : "alice";
                }
                Match tMatch = TextFieldRx.Match(json);
                if (tMatch.Success)
                    text = UnescapeJsonString(tMatch.Groups[1].Value);
                Match pMatch = HermesPrevUserRx.Match(json);
                if (pMatch.Success)
                    prevUser = UnescapeJsonString(pMatch.Groups[1].Value);
                return !string.IsNullOrWhiteSpace(text);
            }

            private static string UnescapeJsonString(string s)
            {
                if (string.IsNullOrEmpty(s)) return "";
                return s.Replace("\\\"", "\"")
                        .Replace("\\n", " ")
                        .Replace("\\r", "")
                        .Replace("\\t", " ")
                        .Replace("\\\\", "\\")
                        .Trim();
            }

            public static bool HasUnclosedVoiceSession(string json)
            {
                if (string.IsNullOrEmpty(json)) return false;
                int lastStart = json.LastIndexOf("\"startedAt\"", StringComparison.Ordinal);
                if (lastStart < 0) return false;
                string tailChat = json.Substring(lastStart);
                return tailChat.IndexOf("\"stoppedAt\"", StringComparison.Ordinal) < 0;
            }

            public static bool ParseActiveVoiceChatJson(string json, out string who, out string text, out string prevUser)
            {
                who = "";
                text = "";
                prevUser = "";
                if (string.IsNullOrEmpty(json)) return false;

                int lastStart = json.LastIndexOf("\"startedAt\"", StringComparison.Ordinal);
                if (lastStart < 0) return false;

                string tailChat = json.Substring(lastStart);
                // VOICE_CHAT_GUARD: If this chat entry already has "stoppedAt", the voice call has ended — never emit stale history!
                if (tailChat.IndexOf("\"stoppedAt\"", StringComparison.Ordinal) >= 0)
                    return false;

                string latestUser = "";
                string latestVoice = "";
                string latestWho = "";

                MatchCollection objs = JsonObjRx.Matches(tailChat);
                for (int i = 0; i < objs.Count; i++)
                {
                    string objStr = objs[i].Value;
                    Match rMatch = RoleFieldRx.Match(objStr);
                    if (!rMatch.Success) continue;
                    string role = rMatch.Groups[1].Value;
                    if (role != "ROLE_USER" && role != "ROLE_VOICE") continue;

                    Match tMatch = TextFieldRx.Match(objStr);
                    if (!tMatch.Success) continue;
                    string val = UnescapeJsonString(tMatch.Groups[1].Value);
                    if (string.IsNullOrWhiteSpace(val)) continue;

                    if (role == "ROLE_USER")
                    {
                        latestUser = val;
                        latestWho = "you";
                    }
                    else if (role == "ROLE_VOICE")
                    {
                        latestVoice = val;
                        latestWho = "alice";
                    }
                }

                if (string.IsNullOrEmpty(latestWho)) return false;
                who = latestWho;
                text = (latestWho == "you") ? latestUser : latestVoice;
                prevUser = (latestWho == "alice") ? latestUser : "";
                return !string.IsNullOrWhiteSpace(text);
            }

            private static void OnVoiceChatFsEvent(object sender, FileSystemEventArgs e)
            {
                if (e == null || string.IsNullOrEmpty(e.FullPath)) return;
                if (!e.FullPath.EndsWith(".json", StringComparison.OrdinalIgnoreCase)) return;
                lock (WatcherLock)
                {
                    _latestVoiceChatPath = e.FullPath;
                }
                Interlocked.Increment(ref _vcDirtyGen);
                AudioWakeUiaEvent.Set();
            }

            private static string FindNewestVoiceChatFile(string dir)
            {
                if (string.IsNullOrEmpty(dir) || !Directory.Exists(dir)) return null;
                string bestPath = null;
                DateTime bestTime = DateTime.MinValue;
                string[] files = Directory.GetFiles(dir, "*.json");
                for (int i = 0; i < files.Length; i++)
                {
                    DateTime wt = File.GetLastWriteTimeUtc(files[i]);
                    if (wt > bestTime)
                    {
                        bestTime = wt;
                        bestPath = files[i];
                    }
                }
                return bestPath;
            }

            private static void EnsureVoiceChatsWatcher()
            {
                if (_vcWatcher != null) return;
                DateTime now = DateTime.UtcNow;
                if (now < _nextDirProbeUtc) return;
                _nextDirProbeUtc = now.AddSeconds(10.0);

                try
                {
                    string voiceChatsDir = Path.Combine(
                        Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),
                        ".gemini", "antigravity", "voice_chats");
                    if (!Directory.Exists(voiceChatsDir))
                        return; // Soft fallback when folder does not exist yet

                    lock (WatcherLock)
                    {
                        if (_vcWatcher != null) return;
                        _voiceChatsDir = voiceChatsDir;

                        string bestPath = FindNewestVoiceChatFile(voiceChatsDir);
                        if (bestPath != null)
                        {
                            _latestVoiceChatPath = bestPath;
                            Interlocked.Increment(ref _vcDirtyGen);
                        }

                        // Watch all events in voice_chats so atomic .tmp -> .json MoveFileExW replacements never get filtered out
                        var fsw = new FileSystemWatcher(voiceChatsDir);
                        fsw.NotifyFilter = NotifyFilters.FileName | NotifyFilters.LastWrite | NotifyFilters.Size | NotifyFilters.CreationTime;
                        fsw.IncludeSubdirectories = false;
                        fsw.Created += OnVoiceChatFsEvent;
                        fsw.Changed += OnVoiceChatFsEvent;
                        fsw.Deleted += OnVoiceChatFsEvent;
                        fsw.Renamed += (s, ev) => OnVoiceChatFsEvent(s, ev);
                        fsw.Error += (s, ev) =>
                        {
                            lock (WatcherLock)
                            {
                                try { if (_vcWatcher != null) _vcWatcher.Dispose(); } catch { }
                                _vcWatcher = null;
                            }
                        };
                        fsw.EnableRaisingEvents = true;
                        _vcWatcher = fsw;
                    }
                }
                catch
                {
                    // Soft fallback: never throw if folder is missing or inaccessible
                }
            }

            private static string ReadTailUtf8(string path, long fileLen, int maxBytes)
            {
                int readBytes = (int)Math.Min(maxBytes, fileLen);
                if (readBytes <= 0) return "";
                byte[] buf = new byte[readBytes];
                using (FileStream fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                {
                    if (fileLen > readBytes)
                        fs.Seek(fileLen - readBytes, SeekOrigin.Begin);
                    int offset = 0;
                    while (offset < readBytes)
                    {
                        int n = fs.Read(buf, offset, readBytes - offset);
                        if (n <= 0) break;
                        offset += n;
                    }
                }
                return Encoding.UTF8.GetString(buf);
            }

            public static void ResetForSelfTest()
            {
                _cachedHasOpenSession = false;
                _cachedWho = "alice";
                _cachedText = "";
                _cachedPrevUser = "";
                _cachedSourceUtc = DateTime.MinValue;
            }

            public static bool ApplyParsedTailToCache(string vcTail, DateTime fileWriteUtc)
            {
                string pWho, pText, pPrev;
                if (ParseActiveVoiceChatJson(vcTail, out pWho, out pText, out pPrev))
                {
                    _cachedHasOpenSession = true;
                    _cachedWho = pWho;
                    _cachedText = pText;
                    _cachedPrevUser = pPrev;
                    _cachedSourceUtc = fileWriteUtc;
                    _nextNewestPollUtc = DateTime.UtcNow.AddMilliseconds(120.0);
                    return true;
                }

                if (HasUnclosedVoiceSession(vcTail))
                {
                    _cachedHasOpenSession = true;
                    _cachedText = "";
                    _cachedPrevUser = "";
                    _cachedSourceUtc = fileWriteUtc;
                    _nextNewestPollUtc = DateTime.UtcNow.AddMilliseconds(120.0);
                    return false;
                }

                // Session ended ("stoppedAt" written) -> immediately clear cached text so stale transcripts never leak!
                _cachedHasOpenSession = false;
                _cachedText = "";
                _cachedPrevUser = "";
                _cachedSourceUtc = DateTime.MinValue;
                return false;
            }

            public const double StaleUnclosedSessionMaxAgeSec = 8.0;

            public static bool IsUnclosedSessionAlive(
                bool hasUnclosedJson,
                DateTime fileWriteUtc,
                DateTime nowUtc,
                bool foundVoiceMode,
                bool aliceCaptureActive,
                bool aliceRenderActive)
            {
                if (!hasUnclosedJson) return false;
                if (foundVoiceMode || aliceCaptureActive || aliceRenderActive)
                    return true;
                if (fileWriteUtc == DateTime.MinValue)
                    return false;
                double ageSec = (nowUtc - fileWriteUtc).TotalSeconds;
                return ageSec <= StaleUnclosedSessionMaxAgeSec;
            }

            public static bool TryGetLatestActive(
                bool foundVoiceMode,
                bool aliceCaptureActive,
                bool aliceRenderActive,
                out bool hasOpenSession,
                out string who,
                out string text,
                out string prevUser,
                out DateTime writeUtc)
            {
                hasOpenSession = _cachedHasOpenSession;
                who = _cachedWho;
                text = _cachedText;
                prevUser = _cachedPrevUser;
                writeUtc = _cachedSourceUtc;

                try
                {
                    EnsureVoiceChatsWatcher();
                    DateTime now = DateTime.UtcNow;
                    bool liveSignal = foundVoiceMode || aliceCaptureActive || aliceRenderActive;
                    bool cachedStillFresh = IsUnclosedSessionAlive(
                        _cachedHasOpenSession,
                        _cachedSourceUtc,
                        now,
                        foundVoiceMode,
                        aliceCaptureActive,
                        aliceRenderActive);

                    // Backup atomic-rename poll (120ms ONLY during active audio/UIA OR fresh <=8.0s open voice_chat session; 0% NTFS polling on stale unclosed files since FSW catches writes!)
                    if (_voiceChatsDir != null && (liveSignal || cachedStillFresh || _vcWatcher == null) && now >= _nextNewestPollUtc)
                    {
                        _nextNewestPollUtc = now.AddMilliseconds((liveSignal || cachedStillFresh) ? 120.0 : 2500.0);
                        string newest = FindNewestVoiceChatFile(_voiceChatsDir);
                        if (!string.IsNullOrEmpty(newest))
                        {
                            FileInfo nfi = new FileInfo(newest);
                            if (nfi.Exists && (newest != _lastReadPath || nfi.LastWriteTimeUtc != _lastReadWriteUtc || nfi.Length != _lastReadLength))
                            {
                                lock (WatcherLock)
                                {
                                    _latestVoiceChatPath = newest;
                                }
                                Interlocked.Increment(ref _vcDirtyGen);
                            }
                        }
                    }

                    int curGen = Volatile.Read(ref _vcDirtyGen);
                    if (curGen != _vcProcessedGen)
                    {
                        string targetPath;
                        lock (WatcherLock)
                        {
                            targetPath = _latestVoiceChatPath;
                        }

                        if (!string.IsNullOrEmpty(targetPath) && File.Exists(targetPath))
                        {
                            FileInfo vfi = new FileInfo(targetPath);
                            if (vfi.Length > 0)
                            {
                                string vcTail = ReadTailUtf8(targetPath, vfi.Length, 65536);
                                ApplyParsedTailToCache(vcTail, vfi.LastWriteTimeUtc);
                                _lastReadPath = targetPath;
                                _lastReadWriteUtc = vfi.LastWriteTimeUtc;
                                _lastReadLength = vfi.Length;
                                _vcProcessedGen = curGen; // Mark processed ONLY after read succeeded!
                            }
                        }
                    }

                    // Check optional Hermes direct voice bridge (~/.spacedive/hermes-voice.json) alongside AGY voice_chats/*.json
                    try
                    {
                        if (File.Exists(HermesVoiceStatePath))
                        {
                            FileInfo hfi = new FileInfo(HermesVoiceStatePath);
                            if (hfi.Length > 0 && (hfi.LastWriteTimeUtc != _lastHermesReadUtc || hfi.Length != _lastHermesReadLen))
                            {
                                string hRaw = ReadTailUtf8(HermesVoiceStatePath, hfi.Length, 16384);
                                bool hAct;
                                string hWho, hText, hPrev;
                                ParseHermesVoiceJson(hRaw, out hAct, out hWho, out hText, out hPrev);
                                _hermesHasOpen = hAct;
                                _hermesWho = hWho;
                                _hermesText = hAct ? hText : "";
                                _hermesPrevUser = hAct ? hPrev : "";
                                _hermesSourceUtc = hAct ? hfi.LastWriteTimeUtc : DateTime.MinValue;
                                _lastHermesReadUtc = hfi.LastWriteTimeUtc;
                                _lastHermesReadLen = hfi.Length;
                            }
                        }
                        else
                        {
                            _hermesHasOpen = false;
                            _hermesText = "";
                            _hermesPrevUser = "";
                            _hermesSourceUtc = DateTime.MinValue;
                        }
                    }
                    catch { }

                    bool hermesAlive = IsUnclosedSessionAlive(
                        _hermesHasOpen,
                        _hermesSourceUtc,
                        now,
                        foundVoiceMode,
                        aliceCaptureActive,
                        aliceRenderActive);

                    // Stale unclosed voice_chats/*.json expiry guard: if age > 8.0s with zero UIA callbar and zero CoreAudio session, treat as inactive!
                    bool sessionAlive = IsUnclosedSessionAlive(
                        _cachedHasOpenSession,
                        _cachedSourceUtc,
                        now,
                        foundVoiceMode,
                        aliceCaptureActive,
                        aliceRenderActive);

                    if (hermesAlive && (!sessionAlive || _hermesSourceUtc >= _cachedSourceUtc))
                    {
                        hasOpenSession = true;
                        who = _hermesWho;
                        text = _hermesText;
                        prevUser = _hermesPrevUser;
                        writeUtc = _hermesSourceUtc;
                        return !string.IsNullOrWhiteSpace(text);
                    }

                    hasOpenSession = sessionAlive;
                    who = _cachedWho;
                    text = sessionAlive ? _cachedText : "";
                    prevUser = sessionAlive ? _cachedPrevUser : "";
                    writeUtc = _cachedSourceUtc;
                    return sessionAlive && !string.IsNullOrWhiteSpace(text);
                }
                catch
                {
                    return false;
                }
            }
        }

        private static readonly Regex CallTimerOrStatusRx = new Regex(
            @"^(\d{1,2}:\d{2}(:\d{2})?|Listening\.{0,3}|Connecting\.{0,3}|Connected|Muted)$",
            RegexOptions.Compiled | RegexOptions.IgnoreCase);

        /// <summary>
        /// Walks the prefetched CacheRequest(TreeScope.Subtree) voiceGroup in-memory with ZERO cross-process UIA RPCs.
        /// Supports BOTH post-End-button transcript spans and pre-callbar/outside-callbar transcript spans.
        /// </summary>
        private static void WalkCachedVoiceSubtree(
            AutomationElement node,
            ref bool passedEndButton,
            ref bool micMuted,
            ref string headerWho,
            ref bool sawAliceHeader,
            ref bool sawThinkingToken,
            List<string> postEndTokens,
            List<string> outsideCallbarTokens,
            int buttonAncestorTtl,
            int callbarAncestorTtl,
            bool isRoot)
        {
            if (node == null) return;

            int nextButtonTtl = buttonAncestorTtl > 0 ? buttonAncestorTtl - 1 : 0;
            int nextCallbarTtl = callbarAncestorTtl > 0 ? callbarAncestorTtl - 1 : 0;

            if (!isRoot)
            {
                ControlType ct = null;
                string nm = "";
                string cls = "";
                bool isCtrl = true;
                try
                {
                    ct = node.Cached.ControlType;
                    nm = node.Cached.Name ?? "";
                    cls = node.Cached.ClassName ?? "";
                    isCtrl = node.Cached.IsControlElement;
                }
                catch
                {
                    return;
                }

                if (cls.IndexOf("callbar", StringComparison.OrdinalIgnoreCase) >= 0)
                    nextCallbarTtl = 4;

                if (isCtrl && ct == ControlType.Button)
                {
                    if (nm.IndexOf("Unmute mic", StringComparison.OrdinalIgnoreCase) >= 0 ||
                        nm.IndexOf("Unmute microphone", StringComparison.OrdinalIgnoreCase) >= 0)
                    {
                        micMuted = true;
                    }
                    if (nm.IndexOf("End", StringComparison.OrdinalIgnoreCase) >= 0 ||
                        nm.IndexOf("Hang up", StringComparison.OrdinalIgnoreCase) >= 0 ||
                        nm.IndexOf("Disconnect", StringComparison.OrdinalIgnoreCase) >= 0 ||
                        nm.IndexOf("Leave voice", StringComparison.OrdinalIgnoreCase) >= 0 ||
                        nm.IndexOf("Stop dictation", StringComparison.OrdinalIgnoreCase) >= 0 ||
                        nm.IndexOf("Stop voice", StringComparison.OrdinalIgnoreCase) >= 0)
                    {
                        passedEndButton = true;
                    }
                    nextButtonTtl = 3;
                }
                else if (isCtrl && ct == ControlType.Text)
                {
                    string hTrim = nm.Trim();
                    bool isSpeakerLabel = false;
                    if (hTrim.Equals("You", StringComparison.OrdinalIgnoreCase))
                    {
                        headerWho = "you";
                        isSpeakerLabel = true;
                    }
                    else if (hTrim.Equals("Antigravity", StringComparison.OrdinalIgnoreCase) ||
                             hTrim.Equals("Hermes", StringComparison.OrdinalIgnoreCase) ||
                             hTrim.Equals("Alice", StringComparison.OrdinalIgnoreCase) ||
                             hTrim.Equals("Assistant", StringComparison.OrdinalIgnoreCase) ||
                             hTrim.Equals("Gemini", StringComparison.OrdinalIgnoreCase))
                    {
                        headerWho = "alice";
                        sawAliceHeader = true;
                        isSpeakerLabel = true;
                    }

                    bool isThinkingStatus = buttonAncestorTtl == 0 && VoiceTextAssembler.IsThinkingStatusToken(hTrim);
                    if (isThinkingStatus)
                    {
                        sawThinkingToken = true;
                    }

                    if (buttonAncestorTtl == 0 && callbarAncestorTtl == 0 && !isThinkingStatus)
                    {
                        if (passedEndButton)
                        {
                            postEndTokens.Add(nm);
                        }
                        else if (!isSpeakerLabel && !CallTimerOrStatusRx.IsMatch(hTrim))
                        {
                            outsideCallbarTokens.Add(nm);
                        }
                    }
                }
            }

            AutomationElementCollection kids = null;
            try { kids = node.CachedChildren; } catch { kids = null; }
            if (kids != null)
            {
                int count = kids.Count;
                for (int i = 0; i < count; i++)
                {
                    WalkCachedVoiceSubtree(
                        kids[i],
                        ref passedEndButton,
                        ref micMuted,
                        ref headerWho,
                        ref sawAliceHeader,
                        ref sawThinkingToken,
                        postEndTokens,
                        outsideCallbarTokens,
                        nextButtonTtl,
                        nextCallbarTtl,
                        false);
                }
            }
        }

        private static List<IntPtr> EnumAliceTopWindowsFast()
        {
            var hwnds = new List<IntPtr>(4);
            try
            {
                NativeWin32.EnumWindows((hWnd, lParam) =>
                {
                    try
                    {
                        if (!NativeWin32.IsWindowVisible(hWnd) && SmartBackgroundParker.ParkedHwnd != hWnd)
                            return true;
                        uint pid;
                        NativeWin32.GetWindowThreadProcessId(hWnd, out pid);
                        if (pid != 0 && IsAliceProcess(pid))
                            hwnds.Add(hWnd);
                    }
                    catch { }
                    return true;
                }, IntPtr.Zero);
            }
            catch { }
            return hwnds;
        }

        private static readonly object DiscoveredVoiceLock = new object();
        private static AutomationElement _pendingDiscoveredVoiceGroup = null;
        private static IntPtr _pendingDiscoveredVoiceHwnd = IntPtr.Zero;
        private static int _uiaDiscoveryInFlight = 0;

        private static void StartAsyncVoiceGroupDiscovery(bool activeAudioOrFile, IntPtr activeVoiceHwnd, bool activeVoiceWasMaximized)
        {
            if (Interlocked.CompareExchange(ref _uiaDiscoveryInFlight, 1, 0) != 0)
                return;

            var probeThread = new Thread(() =>
            {
                try
                {
                    var probeCache = new CacheRequest();
                    probeCache.Add(AutomationElement.NameProperty);
                    probeCache.Add(AutomationElement.ClassNameProperty);
                    probeCache.Add(AutomationElement.ControlTypeProperty);
                    probeCache.TreeScope = TreeScope.Element;

                    List<IntPtr> aliceHwnds = EnumAliceTopWindowsFast();
                    for (int hIdx = 0; hIdx < aliceHwnds.Count; hIdx++)
                    {
                        if (ShouldExit) break;
                        IntPtr wHwnd = aliceHwnds[hIdx];
                        if (NativeWin32.IsIconic(wHwnd))
                        {
                            if ((activeVoiceHwnd == wHwnd || activeAudioOrFile) &&
                                SmartBackgroundParker.TryParkMinimizedWindow(wHwnd, activeVoiceWasMaximized))
                            {
                                // Un-iconic in background park; proceed to locate live Voice Mode DOM
                            }
                            else
                            {
                                continue;
                            }
                        }

                        try
                        {
                            AutomationElement wEl;
                            using (probeCache.Activate())
                            {
                                wEl = AutomationElement.FromHandle(wHwnd);
                            }
                            if (wEl != null)
                            {
                                AutomationElement vg = FindVoiceModeGroupInWindow(wEl, probeCache, activeAudioOrFile);
                                if (vg != null)
                                {
                                    lock (DiscoveredVoiceLock)
                                    {
                                        _pendingDiscoveredVoiceGroup = vg;
                                        _pendingDiscoveredVoiceHwnd = wHwnd;
                                    }
                                    AudioWakeUiaEvent.Set();
                                    break;
                                }
                            }
                        }
                        catch { }
                    }
                }
                catch { }
                finally
                {
                    Interlocked.Exchange(ref _uiaDiscoveryInFlight, 0);
                }
            });
            probeThread.SetApartmentState(ApartmentState.MTA);
            probeThread.IsBackground = true;
            probeThread.Start();
        }
        private static void RunUiaVoiceCardWatcher()
        {
            AutomationElement cachedVoiceGroup = null;
            IntPtr cachedVoiceGroupHwnd = IntPtr.Zero;
            string lastUiaBody = "";
            string lastUiaWho = "alice";
            bool lastUiaThinking = false;
            DateTime lastUiaChangeUtc = DateTime.MinValue;
            DateTime nextIdleWindowProbeUtc = DateTime.UtcNow.AddSeconds(0.8);
            bool didInitialIdleProbe = false;
            string lastSignature = "";
            string lastYouPartialEmitted = "";
            string rememberedUserTurn = "";
            string rememberedActiveWho = "alice";
            string rememberedActiveText = "";
            IntPtr activeVoiceHwnd = IntPtr.Zero;
            bool activeVoiceWasMaximized = false;
            int missingUiaTicks = 0;

            var voiceSubtreeCache = new CacheRequest();
            voiceSubtreeCache.Add(AutomationElement.NameProperty);
            voiceSubtreeCache.Add(AutomationElement.ClassNameProperty);
            voiceSubtreeCache.Add(AutomationElement.ControlTypeProperty);
            voiceSubtreeCache.Add(AutomationElement.IsControlElementProperty);
            voiceSubtreeCache.TreeFilter = Automation.RawViewCondition;
            voiceSubtreeCache.TreeScope = TreeScope.Subtree;

            while (!ShouldExit)
            {
                try
                {
                    DateTime now = DateTime.UtcNow;
                    bool coreAudioCaptureActive = LatestAliceCaptureActive;
                    bool coreAudioRenderActive = LatestAliceRenderActive;
                    bool coreAudioAnyActive = coreAudioCaptureActive || coreAudioRenderActive;

                    // 1. Always check un-gated TranscriptFallback (~/.gemini/antigravity/voice_chats/*.json) FIRST (<0.1ms)
                    bool fileSessionOpen;
                    string fbWho, fbText, fbPrevUser;
                    DateTime fbWriteUtc;
                    bool hasFileTranscript = TranscriptFallback.TryGetLatestActive(
                        UiaVoiceModeActive,
                        coreAudioCaptureActive,
                        coreAudioRenderActive,
                        out fileSessionOpen,
                        out fbWho,
                        out fbText,
                        out fbPrevUser,
                        out fbWriteUtc);

                    // Instant emission path when voice_chats/*.json already has an active transcript before UIA even probes!
                    if (hasFileTranscript && cachedVoiceGroup == null)
                    {
                        if (fbWho == "you")
                            Interlocked.Exchange(ref _lastAuthoritativeYouTicksUtc, now.Ticks);
                        else
                            Interlocked.Exchange(ref _lastAuthoritativeAliceTicksUtc, now.Ticks);

                        if (!string.IsNullOrWhiteSpace(fbPrevUser))
                            rememberedUserTurn = fbPrevUser;
                        else if (fbWho == "you" && !string.IsNullOrWhiteSpace(fbText))
                            rememberedUserTurn = fbText;

                        rememberedActiveWho = fbWho;
                        rememberedActiveText = fbText;
                        VoiceCardOpen = true;

                        if (fbWho == "you" && fbText != lastYouPartialEmitted)
                        {
                            lastYouPartialEmitted = fbText;
                            EmitJson(string.Format("{{\"ev\":\"you_partial\",\"text\":\"{0}\"}}", EscapeJson(fbText)));
                        }
                        string fastPrev = (fbWho == "alice") ? rememberedUserTurn : "";
                        string fastSig = "1|F|" + fbWho + "|" + fbText + "|" + fastPrev;
                        if (fastSig != lastSignature)
                        {
                            lastSignature = fastSig;
                            EmitJson(string.Format(
                                "{{\"ev\":\"voice_chat\",\"active\":true,\"who\":\"{0}\",\"text\":\"{1}\",\"prevUser\":\"{2}\"}}",
                                EscapeJson(fbWho),
                                EscapeJson(fbText),
                                EscapeJson(fastPrev)
                            ));
                        }
                    }

                    // 2. If user minimized Antigravity during an active Voice Mode call, park transparently so UIA stays 60fps
                    if (activeVoiceHwnd != IntPtr.Zero && NativeWin32.IsWindow(activeVoiceHwnd) && NativeWin32.IsIconic(activeVoiceHwnd))
                    {
                        if (SmartBackgroundParker.TryParkMinimizedWindow(activeVoiceHwnd, activeVoiceWasMaximized))
                        {
                            cachedVoiceGroup = null;
                            cachedVoiceGroupHwnd = IntPtr.Zero;
                            nextIdleWindowProbeUtc = DateTime.MinValue;
                        }
                    }

                    if (cachedVoiceGroupHwnd != IntPtr.Zero && !NativeWin32.IsWindow(cachedVoiceGroupHwnd))
                    {
                        cachedVoiceGroup = null;
                        cachedVoiceGroupHwnd = IntPtr.Zero;
                    }

                    // Pick up any newly discovered Voice Mode UIA group from the non-blocking MTA discovery worker
                    if (cachedVoiceGroup == null)
                    {
                        lock (DiscoveredVoiceLock)
                        {
                            if (_pendingDiscoveredVoiceGroup != null)
                            {
                                cachedVoiceGroup = _pendingDiscoveredVoiceGroup;
                                cachedVoiceGroupHwnd = _pendingDiscoveredVoiceHwnd;
                                _pendingDiscoveredVoiceGroup = null;
                                _pendingDiscoveredVoiceHwnd = IntPtr.Zero;
                            }
                        }
                    }

                    // 3. Non-blocking async Voice Mode UIA discovery (never blocks the 70ms transcript/emitter loop!)
                    if (ResetWindowProbeRequested)
                    {
                        ResetWindowProbeRequested = false;
                        nextIdleWindowProbeUtc = DateTime.MinValue;
                    }

                    bool wantUiaWindowProbe =
                        cachedVoiceGroup == null &&
                        now >= nextIdleWindowProbeUtc &&
                        (coreAudioAnyActive || fileSessionOpen || VoiceCardOpen || !didInitialIdleProbe);

                    if (wantUiaWindowProbe)
                    {
                        didInitialIdleProbe = true;
                        nextIdleWindowProbeUtc = now.AddSeconds((coreAudioAnyActive || fileSessionOpen) ? 1.5 : 8.0);
                        StartAsyncVoiceGroupDiscovery(
                            coreAudioCaptureActive || fileSessionOpen,
                            activeVoiceHwnd,
                            activeVoiceWasMaximized);
                    }

                    // 4. Prefetch the live Voice Mode UIA subtree in a single bulk cross-process call
                    bool foundUiaVoiceMode = false;
                    bool micMuted = false;
                    bool uiaThinkingDetected = false;
                    string uiaWho = "alice";
                    string uiaBodyText = "";
                    IntPtr matchedVoiceHwnd = IntPtr.Zero;

                    if (cachedVoiceGroup != null)
                    {
                        if (cachedVoiceGroupHwnd != IntPtr.Zero && NativeWin32.IsIconic(cachedVoiceGroupHwnd))
                        {
                            if (SmartBackgroundParker.TryParkMinimizedWindow(cachedVoiceGroupHwnd, activeVoiceWasMaximized))
                            {
                                cachedVoiceGroup = null;
                                cachedVoiceGroupHwnd = IntPtr.Zero;
                            }
                        }
                        else
                        {
                            try
                            {
                                AutomationElement cachedVoiceRoot = cachedVoiceGroup.GetUpdatedCache(voiceSubtreeCache);
                                AutomationElementCollection rootKids = null;
                                try { rootKids = cachedVoiceRoot.CachedChildren; } catch { rootKids = null; }

                                // In Chromium AXPlatformNodeWin, an unmounted React tab/voice card returns 0 children without throwing!
                                if (rootKids != null && rootKids.Count > 0)
                                {
                                    foundUiaVoiceMode = true;
                                    matchedVoiceHwnd = cachedVoiceGroupHwnd;
                                    bool passedEndButton = false;
                                    bool sawAliceHeader = false;
                                    bool sawThinkingToken = false;
                                    var postEndTokens = new List<string>(64);
                                    var outsideCallbarTokens = new List<string>(64);
                                    WalkCachedVoiceSubtree(
                                        cachedVoiceRoot,
                                        ref passedEndButton,
                                        ref micMuted,
                                        ref uiaWho,
                                        ref sawAliceHeader,
                                        ref sawThinkingToken,
                                        postEndTokens,
                                        outsideCallbarTokens,
                                        0,
                                        0,
                                        true);
                                    List<string> chosenTokens = postEndTokens.Count > 0 ? postEndTokens : outsideCallbarTokens;
                                    uiaBodyText = VoiceTextAssembler.AssembleParagraphTokens(chosenTokens);
                                    uiaThinkingDetected =
                                        sawThinkingToken ||
                                        (sawAliceHeader && uiaWho == "alice" && string.IsNullOrWhiteSpace(uiaBodyText));
                                    lastUiaThinking = uiaThinkingDetected;
                                }
                                else
                                {
                                    cachedVoiceGroup = null;
                                    cachedVoiceGroupHwnd = IntPtr.Zero;
                                    nextIdleWindowProbeUtc = DateTime.MinValue;
                                }
                            }
                            catch
                            {
                                cachedVoiceGroup = null;
                                cachedVoiceGroupHwnd = IntPtr.Zero;
                                nextIdleWindowProbeUtc = DateTime.MinValue;
                            }
                        }
                    }

                    if (foundUiaVoiceMode)
                    {
                        missingUiaTicks = 0;
                        if (matchedVoiceHwnd != IntPtr.Zero)
                        {
                            activeVoiceHwnd = matchedVoiceHwnd;
                            if (!SmartBackgroundParker.IsParked && !NativeWin32.IsIconic(matchedVoiceHwnd))
                            {
                                var wp = new NativeWin32.WINDOWPLACEMENT();
                                wp.length = Marshal.SizeOf(typeof(NativeWin32.WINDOWPLACEMENT));
                                if (NativeWin32.GetWindowPlacement(matchedVoiceHwnd, ref wp))
                                {
                                    activeVoiceWasMaximized = (wp.showCmd == (uint)NativeWin32.SW_SHOWMAXIMIZED);
                                }
                            }
                        }

                        if (!string.IsNullOrWhiteSpace(uiaBodyText) && (uiaBodyText != lastUiaBody || uiaWho != lastUiaWho))
                        {
                            lastUiaBody = uiaBodyText;
                            lastUiaWho = uiaWho;
                            lastUiaChangeUtc = now;
                            if (uiaWho == "you")
                                Interlocked.Exchange(ref _lastAuthoritativeYouTicksUtc, now.Ticks);
                            else
                                Interlocked.Exchange(ref _lastAuthoritativeAliceTicksUtc, now.Ticks);
                        }
                    }
                    else
                    {
                        if (activeVoiceHwnd != IntPtr.Zero && NativeWin32.IsWindow(activeVoiceHwnd) && NativeWin32.IsIconic(activeVoiceHwnd))
                        {
                            foundUiaVoiceMode = true;
                            uiaWho = lastUiaWho;
                            uiaBodyText = lastUiaBody;
                            uiaThinkingDetected = lastUiaThinking;
                        }
                        else
                        {
                            missingUiaTicks++;
                            bool fileFreshWithoutUia = TranscriptFallback.IsUnclosedSessionAlive(
                                fileSessionOpen,
                                fbWriteUtc,
                                now,
                                false,
                                coreAudioCaptureActive,
                                coreAudioRenderActive);
                            if (missingUiaTicks >= 3 && !coreAudioCaptureActive && !fileFreshWithoutUia)
                            {
                                if (SmartBackgroundParker.IsParked)
                                {
                                    SmartBackgroundParker.Unpark(false, true);
                                }
                                activeVoiceHwnd = IntPtr.Zero;
                                lastUiaThinking = false;
                            }
                            else if (activeVoiceHwnd != IntPtr.Zero && missingUiaTicks < 3)
                            {
                                foundUiaVoiceMode = true;
                                uiaWho = lastUiaWho;
                                uiaBodyText = lastUiaBody;
                                uiaThinkingDetected = lastUiaThinking;
                            }
                        }
                    }

                    // Re-validate TranscriptFallback with the current tick's foundUiaVoiceMode so stale (>8.0s) unclosed .json files never latch VoiceCardOpen!
                    fileSessionOpen = TranscriptFallback.IsUnclosedSessionAlive(
                        fileSessionOpen,
                        fbWriteUtc,
                        now,
                        foundUiaVoiceMode,
                        coreAudioCaptureActive,
                        coreAudioRenderActive);
                    if (!fileSessionOpen)
                    {
                        hasFileTranscript = false;
                        fbText = "";
                        fbPrevUser = "";
                    }

                    // 5. Fuse all 3 ground-truth signals: UIA Voice Mode OR CoreAudio Active Capture Session OR Fresh/Audio-Backed Open voice_chats Session
                    bool overallVoiceActive =
                        foundUiaVoiceMode ||
                        coreAudioCaptureActive ||
                        fileSessionOpen;

                    UiaVoiceModeActive = foundUiaVoiceMode;
                    VoiceMicMuted = micMuted;

                    string finalWho = "alice";
                    string finalText = "";
                    bool useFileOverUia = false;

                    if (overallVoiceActive)
                    {
                        if (hasFileTranscript)
                        {
                            if (fbWho == "you")
                                Interlocked.Exchange(ref _lastAuthoritativeYouTicksUtc, now.Ticks);
                            else
                                Interlocked.Exchange(ref _lastAuthoritativeAliceTicksUtc, now.Ticks);
                        }

                        // Priority 1: Non-empty live UIA streaming tokens (unless voice_chats JSON has a newer turn)
                        useFileOverUia =
                            hasFileTranscript &&
                            (string.IsNullOrWhiteSpace(uiaBodyText) || fbWriteUtc > lastUiaChangeUtc.AddSeconds(0.55));

                        if (useFileOverUia)
                        {
                            finalWho = fbWho;
                            finalText = fbText;
                            if (!string.IsNullOrWhiteSpace(fbPrevUser))
                                rememberedUserTurn = fbPrevUser;
                            else if (fbWho == "you" && !string.IsNullOrWhiteSpace(fbText))
                                rememberedUserTurn = fbText;
                        }
                        else if (!string.IsNullOrWhiteSpace(uiaBodyText))
                        {
                            finalWho = uiaWho;
                            finalText = uiaBodyText;
                            if (uiaWho == "you")
                                rememberedUserTurn = uiaBodyText;
                        }
                        else
                        {
                            // Priority 3: Tier-3 Native WASAPI -> Gemini Audio STT fallback when UIA & JSON have no text yet
                            string sttWho = "";
                            string sttText = "";
                            string sttPrev = "";
                            DateTime sttUtc = DateTime.MinValue;
                            lock (SttStateLock)
                            {
                                sttWho = _sttFallbackWho;
                                sttText = _sttFallbackText;
                                sttPrev = _sttFallbackPrevUser;
                                sttUtc = _sttFallbackUtc;
                            }

                            if (!string.IsNullOrWhiteSpace(sttText) && (now - sttUtc).TotalSeconds <= 22.0)
                            {
                                finalWho = sttWho;
                                finalText = sttText;
                                if (sttWho == "you")
                                    rememberedUserTurn = sttText;
                                else if (!string.IsNullOrWhiteSpace(sttPrev) && string.IsNullOrWhiteSpace(rememberedUserTurn))
                                    rememberedUserTurn = sttPrev;
                            }
                            else if (!string.IsNullOrWhiteSpace(rememberedActiveText) && !(uiaThinkingDetected && rememberedActiveWho == "alice"))
                            {
                                // Keep last active turn visible across brief inter-turn / ROLE_HANDOFF pauses
                                finalWho = rememberedActiveWho;
                                finalText = rememberedActiveText;
                            }
                        }

                        if (!string.IsNullOrWhiteSpace(finalText))
                        {
                            rememberedActiveWho = finalWho;
                            rememberedActiveText = finalText;
                        }
                    }
                    else
                    {
                        if (SmartBackgroundParker.IsParked)
                        {
                            SmartBackgroundParker.Unpark(false, true);
                        }
                        rememberedUserTurn = "";
                        rememberedActiveText = "";
                        lastUiaBody = "";
                        lastUiaThinking = false;
                        lock (SttStateLock)
                        {
                            _sttFallbackWho = "";
                            _sttFallbackText = "";
                            _sttFallbackPrevUser = "";
                            _sttFallbackUtc = DateTime.MinValue;
                        }
                    }

                    VoiceCardOpen = overallVoiceActive;

                    // Emit streaming partial user transcript immediately so Spacedive pre-warms UIA before speech ends!
                    if (overallVoiceActive && finalWho == "you" && !string.IsNullOrWhiteSpace(finalText))
                    {
                        if (finalText != lastYouPartialEmitted)
                        {
                            lastYouPartialEmitted = finalText;
                            EmitJson(string.Format(
                                "{{\"ev\":\"you_partial\",\"text\":\"{0}\"}}",
                                EscapeJson(finalText)
                            ));
                        }
                    }
                    else
                    {
                        lastYouPartialEmitted = "";
                    }

                    bool aliceSpeakingNow =
                        coreAudioRenderActive ||
                        (uiaWho == "alice" && !string.IsNullOrWhiteSpace(uiaBodyText)) ||
                        (useFileOverUia && fbWho == "alice" && !string.IsNullOrWhiteSpace(fbText));
                    bool emitThinking = overallVoiceActive && uiaThinkingDetected && !aliceSpeakingNow;

                    string prevUserToEmit = (overallVoiceActive && (finalWho == "alice" || emitThinking)) ? rememberedUserTurn : "";
                    string sig = (overallVoiceActive ? "1|" : "0|") + (emitThinking ? "T|" : "F|") + finalWho + "|" + finalText + "|" + prevUserToEmit;
                    if (sig != lastSignature)
                    {
                        lastSignature = sig;
                        EmitJson(string.Format(
                            "{{\"ev\":\"voice_chat\",\"active\":{0},\"who\":\"{1}\",\"text\":\"{2}\",\"prevUser\":\"{3}\"{4}}}",
                            overallVoiceActive ? "true" : "false",
                            EscapeJson(finalWho),
                            EscapeJson(finalText),
                            EscapeJson(prevUserToEmit),
                            emitThinking ? ",\"thinking\":true" : ""
                        ));
                    }
                }
                catch { }

                AudioWakeUiaEvent.WaitOne(VoiceCardOpen ? 70 : 380);
            }
        }

        [MTAThread]
        public static int Main(string[] args)
        {
            try
            {
                if (!NativeWin32.SetProcessDpiAwarenessContext(new IntPtr(-4)))
                    NativeWin32.SetProcessDPIAware();
            }
            catch
            {
                try { NativeWin32.SetProcessDPIAware(); } catch { }
            }

            Console.OutputEncoding = Encoding.UTF8;

            if (args != null && args.Length > 0 && args[0] == "--selftest")
            {
                bool wasapiOk = false;
                bool captureSessionEnumOk = false;
                IMMDeviceEnumerator de = null;
                IMMDevice dev = null;
                IMMDevice capDev = null;
                IAudioSessionManager2 capMgr = null;
                try
                {
                    de = (IMMDeviceEnumerator)(new MMDeviceEnumeratorComObject());
                    wasapiOk = de.GetDefaultAudioEndpoint(EDataFlow.eRender, ERole.eConsole, out dev) == 0 && dev != null;
                    if (AcquireEndpointSessionManager(de, EDataFlow.eCapture, ERole.eCommunications, ref capDev, ref capMgr))
                    {
                        bool activeCap;
                        float dummyPk;
                        captureSessionEnumOk = ReadAliceEndpointState(capMgr, false, out activeCap, out dummyPk);
                    }
                }
                catch { }
                finally
                {
                    ComReleaseHelper.Release(ref capMgr);
                    ComReleaseHelper.Release(ref capDev);
                    ComReleaseHelper.Release(ref dev);
                    ComReleaseHelper.Release(ref de);
                }

                bool uiaOk = false;
                try
                {
                    var cr = new CacheRequest();
                    cr.Add(AutomationElement.ControlTypeProperty);
                    using (cr.Activate())
                    {
                        uiaOk = AutomationElement.RootElement != null;
                    }
                }
                catch { }

                float floatCheck = SharedBandAnalyzer.Int32BitsToSingle(0x3F800000); // IEEE-754 1.0f
                bool zeroAllocFloatOk = Math.Abs(floatCheck - 1.0f) < 1e-6f && SharedBandAnalyzer.Int32BitsToSingle(0) == 0f;
                bool mtaOk = Thread.CurrentThread.GetApartmentState() == ApartmentState.MTA;

                var sampleSpans = new string[] {
                    "Halo!", " ", "Ada", " ", "yang", " ", "bisa", " ", "saya", " ", "bantu",
                    " ", "terkait", " ", "aplikasi", " ", "Spacedive", " ", "atau", " ", "fitur", " ", "lainnya?"
                };
                string assembled = VoiceTextAssembler.AssembleParagraphTokens(sampleSpans);
                bool textOk = assembled == "Halo! Ada yang bisa saya bantu terkait aplikasi Spacedive atau fitur lainnya?";

                string vcWho, vcText, vcPrev;
                bool activeVcOk = TranscriptFallback.ParseActiveVoiceChatJson(
                    "{\"chats\":[{\"startedAt\":\"2026-12-17T03:00:00Z\",\"lines\":[{\"time\":\"2026-12-17T03:00:01Z\",\"text\":\"Tes minimize\",\"role\":\"ROLE_USER\"},{\"spokenChars\":22,\"role\":\"ROLE_VOICE\",\"text\":\"Transkrip tetap jalan.\"}]}]}",
                    out vcWho, out vcText, out vcPrev) && vcWho == "alice" && vcText == "Transkrip tetap jalan." && vcPrev == "Tes minimize";
                string endedWho, endedText, endedPrev;
                bool endedVcRejected = !TranscriptFallback.ParseActiveVoiceChatJson(
                    "{\"chats\":[{\"startedAt\":\"2026-12-17T03:00:00Z\",\"stoppedAt\":\"2026-12-17T03:05:00Z\",\"lines\":[{\"role\":\"ROLE_VOICE\",\"text\":\"Lama\"}]}]}",
                    out endedWho, out endedText, out endedPrev);

                // Verify cache-clear on stoppedAt AND 8.0s stale unclosed session expiry guard when UIA + CoreAudio are inactive
                DateTime testNowUtc = DateTime.UtcNow;
                TranscriptFallback.ResetForSelfTest();
                bool seededOk = TranscriptFallback.ApplyParsedTailToCache(
                    "{\"chats\":[{\"startedAt\":\"2026-12-17T03:00:00Z\",\"lines\":[{\"role\":\"ROLE_VOICE\",\"text\":\"Aktif\"}]}]}",
                    testNowUtc);
                bool freshUnclosedOk = TranscriptFallback.IsUnclosedSessionAlive(
                    true, testNowUtc.AddSeconds(-3.5), testNowUtc, false, false, false);
                bool staleUnclosedExpiredOk = !TranscriptFallback.IsUnclosedSessionAlive(
                    true, testNowUtc.AddSeconds(-8.5), testNowUtc, false, false, false);
                bool liveBackedUnclosedKeptOk =
                    TranscriptFallback.IsUnclosedSessionAlive(true, testNowUtc.AddSeconds(-45.0), testNowUtc, true, false, false) &&
                    TranscriptFallback.IsUnclosedSessionAlive(true, testNowUtc.AddSeconds(-45.0), testNowUtc, false, true, false) &&
                    TranscriptFallback.IsUnclosedSessionAlive(true, testNowUtc.AddSeconds(-45.0), testNowUtc, false, false, true);
                bool clearedOk = !TranscriptFallback.ApplyParsedTailToCache(
                    "{\"chats\":[{\"startedAt\":\"2026-12-17T03:00:00Z\",\"stoppedAt\":\"2026-12-17T03:01:00Z\",\"lines\":[{\"role\":\"ROLE_VOICE\",\"text\":\"Aktif\"}]}]}",
                    testNowUtc);
                TranscriptFallback.ResetForSelfTest();
                bool voiceChatGuardOk =
                    activeVcOk &&
                    endedVcRejected &&
                    seededOk &&
                    freshUnclosedOk &&
                    staleUnclosedExpiredOk &&
                    liveBackedUnclosedKeptOk &&
                    clearedOk;
                bool geminiKeyOk = !string.IsNullOrEmpty(GeminiAudioSttFallback.ResolveGeminiApiKey());
                bool thinkingGuardOk =
                    VoiceTextAssembler.IsThinkingStatusToken("Thinking") &&
                    VoiceTextAssembler.IsThinkingStatusToken("Thinking...") &&
                    VoiceTextAssembler.IsThinkingStatusToken("Thinking\u2026") &&
                    VoiceTextAssembler.IsThinkingStatusToken("Processing") &&
                    VoiceTextAssembler.IsThinkingStatusToken("Working") &&
                    !VoiceTextAssembler.IsThinkingStatusToken("Halo Alice") &&
                    VoiceTextAssembler.AssembleParagraphTokens(new string[] { "Thinking...", "Halo", " ", "dunia" }) == "Halo dunia";

                bool hermesHostOk =
                    IsVoiceHostProcessName("Antigravity") &&
                    IsVoiceHostProcessName("agy-desktop") &&
                    IsVoiceHostProcessName("Hermes") &&
                    IsVoiceHostProcessName("hermes-desktop") &&
                    !IsVoiceHostProcessName("chrome") &&
                    IsAntigravityProcessName("Antigravity") &&
                    !IsAntigravityProcessName("Hermes");
                bool hAct;
                string hWho, hText, hPrev;
                bool hermesJsonOk =
                    TranscriptFallback.ParseHermesVoiceJson(
                        "{\"active\":true,\"who\":\"alice\",\"text\":\"Halo dari Hermes!\",\"prevUser\":\"Buka Spotify\"}",
                        out hAct, out hWho, out hText, out hPrev) &&
                    hAct && hWho == "alice" && hText == "Halo dari Hermes!" && hPrev == "Buka Spotify" &&
                    !TranscriptFallback.ParseHermesVoiceJson("{\"active\":false,\"who\":\"alice\",\"text\":\"Selesai\"}", out hAct, out hWho, out hText, out hPrev);

                Console.WriteLine(
                    "SELFTEST WASAPI=" + wasapiOk +
                    " CAPTURE_SESSION_GUARD=" + captureSessionEnumOk +
                    " UIA=" + uiaOk +
                    " MTA=" + mtaOk +
                    " ZERO_ALLOC_FLOAT=" + zeroAllocFloatOk +
                    " SPAN_ASSEMBLY=" + textOk +
                    " THINKING_GUARD=" + thinkingGuardOk +
                    " VOICE_CHAT_GUARD=" + voiceChatGuardOk +
                    " HERMES_VOICE=" + (hermesHostOk && hermesJsonOk) +
                    " GEMINI_KEY=" + geminiKeyOk);
                return (wasapiOk && captureSessionEnumOk && uiaOk && mtaOk && zeroAllocFloatOk && textOk && thinkingGuardOk && voiceChatGuardOk && hermesHostOk && hermesJsonOk) ? 0 : 1;
            }

            ThreadPool.QueueUserWorkItem(_ => SmartBackgroundParker.RecoverOrphanedAliceWindows());
            AppDomain.CurrentDomain.ProcessExit += (s, e) =>
            {
                ShouldExit = true;
                AudioWakeUiaEvent.Set();
                SmartBackgroundParker.SignalShutdown();
                SmartBackgroundParker.Unpark(false, true);
            };
            Console.CancelKeyPress += (s, e) =>
            {
                ShouldExit = true;
                AudioWakeUiaEvent.Set();
                SmartBackgroundParker.SignalShutdown();
                SmartBackgroundParker.Unpark(false, true);
            };

            var unparkWatch = new Thread(SmartBackgroundParker.RunFastWatchLoop);
            unparkWatch.IsBackground = true;
            unparkWatch.Start();

            var stdinWatch = new Thread(() =>
            {
                try { while (Console.In.ReadLine() != null) { } } catch { }
                ShouldExit = true;
                AudioWakeUiaEvent.Set();
                SmartBackgroundParker.SignalShutdown();
                SmartBackgroundParker.Unpark(false, true);
                Environment.Exit(0);
            });
            stdinWatch.IsBackground = true;
            stdinWatch.Start();

            var audioThread = new Thread(RunWasapiAudioLoop);
            audioThread.SetApartmentState(ApartmentState.MTA);
            audioThread.IsBackground = true;
            audioThread.Start();

            try
            {
                // Ensure UIA reads execute off the STA thread on an MTA thread using bulk CacheRequests
                if (Thread.CurrentThread.GetApartmentState() == ApartmentState.MTA)
                {
                    RunUiaVoiceCardWatcher();
                }
                else
                {
                    var uiaMtaThread = new Thread(RunUiaVoiceCardWatcher);
                    uiaMtaThread.SetApartmentState(ApartmentState.MTA);
                    uiaMtaThread.IsBackground = false;
                    uiaMtaThread.Start();
                    uiaMtaThread.Join();
                }
            }
            finally
            {
                ShouldExit = true;
                SmartBackgroundParker.SignalShutdown();
                SmartBackgroundParker.Unpark(false, true);
            }
            return 0;
        }
    }
}
