<#
.SYNOPSIS
    Zero-dependency Windows audio loopback latency tester (VB-Cable / Listen / EqAPO / HeSuVi / PiDSP).
.DESCRIPTION
    Uses native Windows Multimedia (winmm.dll) waveOut / waveIn at 48 kHz 16-bit so audio goes
    through the real Windows shared-mode stack (including VB-Cable, Listen to this device,
    EqualizerAPO, HeSuVi, and PiDSP UAC2 endpoints) rather than bypassing them like ASIO tools do.
.EXAMPLE
    .\measure_laptop_latency.ps1 -List
    .\measure_laptop_latency.ps1 -OutId 0 -InId 1 -Runs 5 -Label "Baseline Direct"
#>
param(
    [switch]$List,
    [int]$OutId = -1,
    [int]$InId = -1,
    [int]$Runs = 5,
    [string]$Label = "Measurement",
    [double]$ThresholdFactor = 6.0
)

$ErrorActionPreference = "Stop"

$csharp = @"
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Threading;

public static class PiDspLatencyProbe
{
    public const int SAMPLE_RATE = 48000;
    private const uint WHDR_DONE = 0x00000001;
    private const uint CALLBACK_NULL = 0x00000000;

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct WAVEOUTCAPSW
    {
        public ushort wMid;
        public ushort wPid;
        public uint vDriverVersion;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)]
        public string szPname;
        public uint dwFormats;
        public ushort wChannels;
        public ushort wReserved1;
        public uint dwSupport;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct WAVEINCAPSW
    {
        public ushort wMid;
        public ushort wPid;
        public uint vDriverVersion;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)]
        public string szPname;
        public uint dwFormats;
        public ushort wChannels;
        public ushort wReserved1;
    }

    [StructLayout(LayoutKind.Sequential, Pack = 1)]
    public struct WAVEFORMATEX
    {
        public ushort wFormatTag;
        public ushort nChannels;
        public uint nSamplesPerSec;
        public uint nAvgBytesPerSec;
        public ushort nBlockAlign;
        public ushort wBitsPerSample;
        public ushort cbSize;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct WAVEHDR
    {
        public IntPtr lpData;
        public uint dwBufferLength;
        public uint dwBytesRecorded;
        public IntPtr dwUser;
        public uint dwFlags;
        public uint dwLoops;
        public IntPtr lpNext;
        public IntPtr reserved;
    }

    [DllImport("winmm.dll", CharSet = CharSet.Unicode)]
    private static extern uint waveOutGetNumDevs();

    [DllImport("winmm.dll", CharSet = CharSet.Unicode)]
    private static extern int waveOutGetDevCapsW(UIntPtr uDeviceID, out WAVEOUTCAPSW pwoc, uint cbwoc);

    [DllImport("winmm.dll")]
    private static extern int waveOutOpen(out IntPtr phwo, uint uDeviceID, ref WAVEFORMATEX pwfx, IntPtr dwCallback, IntPtr dwInstance, uint fdwOpen);

    [DllImport("winmm.dll")]
    private static extern int waveOutPrepareHeader(IntPtr hwo, IntPtr pwh, uint cbwh);

    [DllImport("winmm.dll")]
    private static extern int waveOutWrite(IntPtr hwo, IntPtr pwh, uint cbwh);

    [DllImport("winmm.dll")]
    private static extern int waveOutReset(IntPtr hwo);

    [DllImport("winmm.dll")]
    private static extern int waveOutUnprepareHeader(IntPtr hwo, IntPtr pwh, uint cbwh);

    [DllImport("winmm.dll")]
    private static extern int waveOutClose(IntPtr hwo);

    [DllImport("winmm.dll", CharSet = CharSet.Unicode)]
    private static extern uint waveInGetNumDevs();

    [DllImport("winmm.dll", CharSet = CharSet.Unicode)]
    private static extern int waveInGetDevCapsW(UIntPtr uDeviceID, out WAVEINCAPSW pwic, uint cbwic);

    [DllImport("winmm.dll")]
    private static extern int waveInOpen(out IntPtr phwi, uint uDeviceID, ref WAVEFORMATEX pwfx, IntPtr dwCallback, IntPtr dwInstance, uint fdwOpen);

    [DllImport("winmm.dll")]
    private static extern int waveInPrepareHeader(IntPtr hwi, IntPtr pwh, uint cbwh);

    [DllImport("winmm.dll")]
    private static extern int waveInAddBuffer(IntPtr hwi, IntPtr pwh, uint cbwh);

    [DllImport("winmm.dll")]
    private static extern int waveInStart(IntPtr hwi);

    [DllImport("winmm.dll")]
    private static extern int waveInStop(IntPtr hwi);

    [DllImport("winmm.dll")]
    private static extern int waveInReset(IntPtr hwi);

    [DllImport("winmm.dll")]
    private static extern int waveInUnprepareHeader(IntPtr hwi, IntPtr pwh, uint cbwh);

    [DllImport("winmm.dll")]
    private static extern int waveInClose(IntPtr hwi);

    public static string[] ListOutputDevices()
    {
        uint count = waveOutGetNumDevs();
        string[] list = new string[count];
        for (uint i = 0; i < count; i++)
        {
            WAVEOUTCAPSW caps;
            int res = waveOutGetDevCapsW(new UIntPtr(i), out caps, (uint)Marshal.SizeOf(typeof(WAVEOUTCAPSW)));
            list[i] = res == 0 ? caps.szPname : "(unknown device)";
        }
        return list;
    }

    public static string[] ListInputDevices()
    {
        uint count = waveInGetNumDevs();
        string[] list = new string[count];
        for (uint i = 0; i < count; i++)
        {
            WAVEINCAPSW caps;
            int res = waveInGetDevCapsW(new UIntPtr(i), out caps, (uint)Marshal.SizeOf(typeof(WAVEINCAPSW)));
            list[i] = res == 0 ? caps.szPname : "(unknown device)";
        }
        return list;
    }

    private static WAVEFORMATEX MakePcmFormat(ushort channels)
    {
        WAVEFORMATEX fmt = new WAVEFORMATEX();
        fmt.wFormatTag = 1;
        fmt.nChannels = channels;
        fmt.nSamplesPerSec = SAMPLE_RATE;
        fmt.wBitsPerSample = 16;
        fmt.nBlockAlign = (ushort)(channels * 2);
        fmt.nAvgBytesPerSec = (uint)(SAMPLE_RATE * fmt.nBlockAlign);
        fmt.cbSize = 0;
        return fmt;
    }

    public static double[] BuildToneTemplate(int samples, double freqHz)
    {
        double[] tmpl = new double[samples];
        for (int i = 0; i < samples; i++)
        {
            double win = 0.5 * (1.0 - Math.Cos(2.0 * Math.PI * i / (samples - 1)));
            tmpl[i] = win * Math.Sin(2.0 * Math.PI * freqHz * i / SAMPLE_RATE);
        }
        return tmpl;
    }

    public static short[] CaptureMono(uint inId, int durationMs)
    {
        int totalSamples = (int)((long)SAMPLE_RATE * durationMs / 1000);
        short[] recBuf = new short[totalSamples];
        WAVEFORMATEX inFmt = MakePcmFormat(1);
        IntPtr hwi = IntPtr.Zero;
        int rc = waveInOpen(out hwi, inId, ref inFmt, IntPtr.Zero, IntPtr.Zero, CALLBACK_NULL);
        if (rc != 0) throw new InvalidOperationException("waveInOpen failed with MMRESULT " + rc);

        GCHandle dataHandle = GCHandle.Alloc(recBuf, GCHandleType.Pinned);
        IntPtr hdrPtr = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(WAVEHDR)));
        try
        {
            WAVEHDR hdr = new WAVEHDR();
            hdr.lpData = dataHandle.AddrOfPinnedObject();
            hdr.dwBufferLength = (uint)(totalSamples * 2);
            Marshal.StructureToPtr(hdr, hdrPtr, false);

            rc = waveInPrepareHeader(hwi, hdrPtr, (uint)Marshal.SizeOf(typeof(WAVEHDR)));
            if (rc != 0) throw new InvalidOperationException("waveInPrepareHeader failed: " + rc);

            rc = waveInAddBuffer(hwi, hdrPtr, (uint)Marshal.SizeOf(typeof(WAVEHDR)));
            if (rc != 0) throw new InvalidOperationException("waveInAddBuffer failed: " + rc);

            rc = waveInStart(hwi);
            if (rc != 0) throw new InvalidOperationException("waveInStart failed: " + rc);

            int waited = 0;
            while (waited < durationMs + 1500)
            {
                WAVEHDR cur = (WAVEHDR)Marshal.PtrToStructure(hdrPtr, typeof(WAVEHDR));
                if ((cur.dwFlags & WHDR_DONE) != 0) break;
                Thread.Sleep(5);
                waited += 5;
            }
            waveInStop(hwi);
            waveInReset(hwi);
            waveInUnprepareHeader(hwi, hdrPtr, (uint)Marshal.SizeOf(typeof(WAVEHDR)));
        }
        finally
        {
            Marshal.FreeHGlobal(hdrPtr);
            dataHandle.Free();
            waveInClose(hwi);
        }
        return recBuf;
    }

    public struct BurstResult
    {
        public short[] Samples;
        public double WriteOffsetMs;
    }

    public static BurstResult CaptureWithBurst(uint outId, uint inId, double[] tmpl, int preRollMs, int captureMs)
    {
        int totalInSamples = (int)((long)SAMPLE_RATE * captureMs / 1000);
        short[] recBuf = new short[totalInSamples];

        // Build stereo playback buffer: 5 ms tone burst + 15 ms silence pad
        int padSamples = SAMPLE_RATE * 15 / 1000;
        int outFrames = tmpl.Length + padSamples;
        short[] playBuf = new short[outFrames * 2];
        for (int i = 0; i < tmpl.Length; i++)
        {
            short v = (short)Math.Round(tmpl[i] * 22937.0); // ~0.70 full scale
            playBuf[i * 2] = v;
            playBuf[i * 2 + 1] = v;
        }

        WAVEFORMATEX inFmt = MakePcmFormat(1);
        WAVEFORMATEX outFmt = MakePcmFormat(2);
        IntPtr hwi = IntPtr.Zero;
        IntPtr hwo = IntPtr.Zero;

        int rc = waveInOpen(out hwi, inId, ref inFmt, IntPtr.Zero, IntPtr.Zero, CALLBACK_NULL);
        if (rc != 0) throw new InvalidOperationException("waveInOpen failed with MMRESULT " + rc);

        rc = waveOutOpen(out hwo, outId, ref outFmt, IntPtr.Zero, IntPtr.Zero, CALLBACK_NULL);
        if (rc != 0)
        {
            waveInClose(hwi);
            throw new InvalidOperationException("waveOutOpen failed with MMRESULT " + rc);
        }

        GCHandle recHandle = GCHandle.Alloc(recBuf, GCHandleType.Pinned);
        GCHandle playHandle = GCHandle.Alloc(playBuf, GCHandleType.Pinned);
        IntPtr inHdrPtr = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(WAVEHDR)));
        IntPtr outHdrPtr = Marshal.AllocHGlobal(Marshal.SizeOf(typeof(WAVEHDR)));
        double writeOffsetMs = 0.0;

        try
        {
            WAVEHDR inHdr = new WAVEHDR();
            inHdr.lpData = recHandle.AddrOfPinnedObject();
            inHdr.dwBufferLength = (uint)(totalInSamples * 2);
            Marshal.StructureToPtr(inHdr, inHdrPtr, false);

            WAVEHDR outHdr = new WAVEHDR();
            outHdr.lpData = playHandle.AddrOfPinnedObject();
            outHdr.dwBufferLength = (uint)(playBuf.Length * 2);
            Marshal.StructureToPtr(outHdr, outHdrPtr, false);

            uint hdrSize = (uint)Marshal.SizeOf(typeof(WAVEHDR));
            if ((rc = waveInPrepareHeader(hwi, inHdrPtr, hdrSize)) != 0)
                throw new InvalidOperationException("waveInPrepareHeader failed: " + rc);
            if ((rc = waveInAddBuffer(hwi, inHdrPtr, hdrSize)) != 0)
                throw new InvalidOperationException("waveInAddBuffer failed: " + rc);
            if ((rc = waveOutPrepareHeader(hwo, outHdrPtr, hdrSize)) != 0)
                throw new InvalidOperationException("waveOutPrepareHeader failed: " + rc);

            Stopwatch sw = Stopwatch.StartNew();
            if ((rc = waveInStart(hwi)) != 0)
                throw new InvalidOperationException("waveInStart failed: " + rc);

            Thread.Sleep(preRollMs);
            double tBefore = sw.Elapsed.TotalMilliseconds;
            if ((rc = waveOutWrite(hwo, outHdrPtr, hdrSize)) != 0)
                throw new InvalidOperationException("waveOutWrite failed: " + rc);
            double tAfter = sw.Elapsed.TotalMilliseconds;
            writeOffsetMs = 0.5 * (tBefore + tAfter);

            int waited = 0;
            while (waited < captureMs + 1500)
            {
                WAVEHDR curIn = (WAVEHDR)Marshal.PtrToStructure(inHdrPtr, typeof(WAVEHDR));
                if ((curIn.dwFlags & WHDR_DONE) != 0) break;
                Thread.Sleep(5);
                waited += 5;
            }

            waveOutReset(hwo);
            waveInStop(hwi);
            waveInReset(hwi);
            waveOutUnprepareHeader(hwo, outHdrPtr, hdrSize);
            waveInUnprepareHeader(hwi, inHdrPtr, hdrSize);
        }
        finally
        {
            Marshal.FreeHGlobal(inHdrPtr);
            Marshal.FreeHGlobal(outHdrPtr);
            recHandle.Free();
            playHandle.Free();
            waveOutClose(hwo);
            waveInClose(hwi);
        }

        BurstResult res = new BurstResult();
        res.Samples = recBuf;
        res.WriteOffsetMs = writeOffsetMs;
        return res;
    }

    public static double[] CorrelateAbs(short[] signal, double[] tmpl)
    {
        int n = signal.Length - tmpl.Length;
        if (n <= 0) return new double[0];
        double[] corr = new double[n];
        double tmplEnergy = 0.0;
        for (int j = 0; j < tmpl.Length; j++) tmplEnergy += tmpl[j] * tmpl[j];
        double scale = 1.0 / (tmplEnergy * 32768.0);

        for (int i = 0; i < n; i++)
        {
            double sum = 0.0;
            for (int j = 0; j < tmpl.Length; j++)
            {
                sum += signal[i + j] * tmpl[j];
            }
            corr[i] = Math.Abs(sum) * scale;
        }
        return corr;
    }
}
"@

Add-Type -TypeDefinition $csharp -Language CSharp

if ($List -or $OutId -lt 0 -or $InId -lt 0) {
    Write-Host ""
    Write-Host "=== Windows Playback (waveOut) Devices ===" -ForegroundColor Cyan
    $outs = [PiDspLatencyProbe]::ListOutputDevices()
    for ($i = 0; $i -lt $outs.Length; $i++) {
        Write-Host ("  [{0}] {1}" -f $i, $outs[$i])
    }

    Write-Host ""
    Write-Host "=== Windows Recording (waveIn) Devices ===" -ForegroundColor Cyan
    $ins = [PiDspLatencyProbe]::ListInputDevices()
    for ($i = 0; $i -lt $ins.Length; $i++) {
        Write-Host ("  [{0}] {1}" -f $i, $ins[$i])
    }

    if (-not $List) {
        Write-Host ""
        Write-Host "Run again with -OutId <index> -InId <index> [-Runs 5] [-Label 'name']" -ForegroundColor Yellow
    }
    exit 0
}

$outs = [PiDspLatencyProbe]::ListOutputDevices()
$ins  = [PiDspLatencyProbe]::ListInputDevices()
if ($OutId -ge $outs.Length) { throw "OutId $OutId is out of range (0..$($outs.Length - 1))" }
if ($InId -ge $ins.Length)   { throw "InId $InId is out of range (0..$($ins.Length - 1))" }

Write-Host ""
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  PiDSP Loopback Latency Probe: $Label"
Write-Host "  Output [$OutId]: $($outs[$OutId])"
Write-Host "  Input  [$InId]: $($ins[$InId])"
Write-Host "  Format: 48 kHz, 16-bit | Runs: $Runs"
Write-Host "==========================================================" -ForegroundColor Cyan

# 5 ms raised-cosine 2 kHz tone burst = 240 samples @ 48 kHz
$tmpl = [PiDspLatencyProbe]::BuildToneTemplate(240, 2000.0)

Write-Host "Capturing 500 ms ambient noise floor..." -ForegroundColor Gray
$noiseSamples = [PiDspLatencyProbe]::CaptureMono([uint32]$InId, 500)
$noiseCorr = [PiDspLatencyProbe]::CorrelateAbs($noiseSamples, $tmpl)
$noisePeak = 0.0
foreach ($v in $noiseCorr) { if ($v -gt $noisePeak) { $noisePeak = $v } }
if ($noisePeak -lt 1e-6) { $noisePeak = 1e-6 }
Write-Host ("Ambient correlation peak: {0:F5}" -f $noisePeak) -ForegroundColor Gray

# Sample audiodg CPU before runs (may require Administrator privileges)
$cpuReadable = $true
$audiodgStart = $null
$swTotal = [System.Diagnostics.Stopwatch]::StartNew()
try {
    $proc = Get-Process audiodg -ErrorAction Stop | Select-Object -First 1
    $audiodgStart = $proc.TotalProcessorTime.TotalMilliseconds
} catch {
    $cpuReadable = $false
}

$latencies = New-Object System.Collections.Generic.List[double]
$preRollMs = 40
$captureMs = 900

for ($r = 1; $r -le $Runs; $r++) {
    $res = [PiDspLatencyProbe]::CaptureWithBurst([uint32]$OutId, [uint32]$InId, $tmpl, $preRollMs, $captureMs)
    $corr = [PiDspLatencyProbe]::CorrelateAbs($res.Samples, $tmpl)

    $startIdx = [Math]::Max(0, [int]($res.WriteOffsetMs * 48.0))
    $maxCorr = 0.0
    for ($i = $startIdx; $i -lt $corr.Length; $i++) {
        if ($corr[$i] -gt $maxCorr) { $maxCorr = $corr[$i] }
    }

    $snr = $maxCorr / $noisePeak
    if ($snr -lt 3.0) {
        Write-Host ("  Run {0}: NO CLEAR BURST (SNR {1:F1}x, peak {2:F5}) - check volume, mute, or mic distance" -f $r, $snr, $maxCorr) -ForegroundColor Red
    } else {
        # Find FIRST sample exceeding threshold to lock onto direct sound rather than reverb tail
        $thresh = [Math]::Max($noisePeak * $ThresholdFactor, $maxCorr * 0.45)
        $firstIdx = -1
        for ($i = $startIdx; $i -lt $corr.Length; $i++) {
            if ($corr[$i] -ge $thresh) {
                $firstIdx = $i
                break
            }
        }
        # Refine to the local peak within the next 3 ms (144 samples)
        $peakIdx = $firstIdx
        $localMax = $corr[$firstIdx]
        $endRef = [Math]::Min($corr.Length - 1, $firstIdx + 144)
        for ($i = $firstIdx; $i -le $endRef; $i++) {
            if ($corr[$i] -gt $localMax) {
                $localMax = $corr[$i]
                $peakIdx = $i
            }
        }

        $arrivalMs = ($peakIdx / 48.0) - $res.WriteOffsetMs
        $latencies.Add($arrivalMs)
        Write-Host ("  Run {0}: {1,7:F2} ms  (SNR {2:F1}x)" -f $r, $arrivalMs, $snr) -ForegroundColor Green
    }
    Start-Sleep -Milliseconds 250
}

$swTotal.Stop()
$cpuText = "N/A (run PowerShell as Administrator to read audiodg CPU)"
if ($cpuReadable -and $null -ne $audiodgStart) {
    try {
        $procEnd = Get-Process audiodg -ErrorAction Stop | Select-Object -First 1
        $deltaCpuMs = $procEnd.TotalProcessorTime.TotalMilliseconds - $audiodgStart
        $elapsedMs = [Math]::Max(1.0, $swTotal.Elapsed.TotalMilliseconds)
        $cpuPct = ($deltaCpuMs / ($elapsedMs * [Environment]::ProcessorCount)) * 100.0
        $cpuText = ("{0:F2}%" -f $cpuPct)
    } catch {
        $cpuText = "N/A (audiodg inaccessible)"
    }
}

Write-Host ""
Write-Host "---------------- Summary: $Label ----------------" -ForegroundColor Cyan
if ($latencies.Count -eq 0) {
    Write-Host "  No valid bursts detected. Increase speaker volume, place mic closer, or use a 3.5mm cable." -ForegroundColor Red
} else {
    $sorted = $latencies.ToArray() | Sort-Object
    $mean = ($sorted | Measure-Object -Average).Average
    $min  = $sorted[0]
    $max  = $sorted[$sorted.Length - 1]
    $mid  = [int]($sorted.Length / 2)
    $median = if ($sorted.Length % 2 -eq 1) { $sorted[$mid] } else { 0.5 * ($sorted[$mid - 1] + $sorted[$mid]) }
    $sumSq = 0.0
    foreach ($x in $sorted) { $sumSq += ($x - $mean) * ($x - $mean) }
    $std = [Math]::Sqrt($sumSq / $sorted.Length)

    Write-Host ("  Valid Runs     : {0}/{1}" -f $latencies.Count, $Runs)
    Write-Host ("  Mean Latency   : {0:F2} ms" -f $mean)
    Write-Host ("  Median Latency : {0:F2} ms" -f $median)
    Write-Host ("  Min / Max      : {0:F2} ms / {1:F2} ms" -f $min, $max)
    Write-Host ("  Jitter (StdDev): {0:F2} ms" -f $std)
    Write-Host ("  audiodg CPU    : {0}" -f $cpuText)
}
Write-Host "--------------------------------------------------" -ForegroundColor Cyan
