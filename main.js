const { app, BrowserWindow, shell, Menu, ipcMain, dialog, net } = require('electron');
const path = require('path');
const os   = require('os');
const fs   = require('fs');
const { execSync, execFile } = require('child_process');
const { autoUpdater } = require('electron-updater');

const VENDIX_URL = process.env.VENDIX_URL || 'https://vendix-production-5c8b.up.railway.app';
const offline = require('./offline');

function createWindow() {
  const win = new BrowserWindow({
    width: 1280,
    height: 800,
    minWidth: 900,
    minHeight: 600,
    icon: path.join(__dirname, 'assets', 'icon.png'),
    title: 'Vendix',
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      nodeIntegration: false,
      contextIsolation: true,
    },
    autoHideMenuBar: true,
    show: false,
  });

  win.loadFile(path.join(__dirname, 'assets', 'loading.html'));
  win.webContents.once('did-finish-load', () => {
    win.loadURL(VENDIX_URL + '/login');
  });
  win.once('ready-to-show', () => win.show());
  offline.instalar(win, VENDIX_URL);

  win.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: 'deny' };
  });

  Menu.setApplicationMenu(null);
}

app.whenReady().then(() => {
  createWindow();
  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });

  setTimeout(() => {
    autoUpdater.checkForUpdatesAndNotify();
  }, 5000);
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') app.quit();
});

// ── Auto-update ───────────────────────────────────────
autoUpdater.on('update-available', () => {
  dialog.showMessageBox({
    type: 'info',
    title: 'Atualização disponível',
    message: 'Uma nova versão do Vendix está disponível e será baixada em segundo plano.',
    buttons: ['OK'],
  });
});

autoUpdater.on('update-downloaded', () => {
  dialog.showMessageBox({
    type: 'info',
    title: 'Atualização pronta',
    message: 'A atualização foi baixada. O Vendix será reiniciado para instalar.',
    buttons: ['Reiniciar agora'],
  }).then(() => autoUpdater.quitAndInstall());
});

// ── Lista impressoras ─────────────────────────────────
ipcMain.handle('get-printers', async () => {
  const win = BrowserWindow.getAllWindows()[0];
  if (!win) return [];
  try {
    const printers = await win.webContents.getPrintersAsync();
    return printers.map(p => p.name);
  } catch (e) {
    return [];
  }
});

// ── Apaga da fila uma notinha que ficou parada (para não sair repetida depois) ──
ipcMain.handle('cancelar-impressao', async (event, printerName, job) => {
  const n = parseInt(job, 10);
  if (!(n > 0)) return false;
  const nome = Buffer.from(String(printerName), 'utf8').toString('base64');
  const cmd = `$n=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('${nome}')); Remove-PrintJob -PrinterName $n -ID ${n} -ErrorAction Stop`;
  return new Promise(resolve => execFile('powershell',
    ['-NoProfile', '-NonInteractive', '-Command', cmd], { timeout: 15000, windowsHide: true }, err => resolve(!err)));
});

// ── Impressão RAW ESC/POS via PowerShell P/Invoke ────
ipcMain.handle('print-raw', async (event, escposUrl, printerName) => {
  try {
    let buffer;
    if (escposUrl.startsWith('data:')) {
      // Notinha montada no próprio computador (sem internet): net.fetch não abre data:
      buffer = Buffer.from(escposUrl.slice(escposUrl.indexOf(',') + 1), 'base64');
    } else {
      // Busca bytes ESC/POS usando a sessão do Electron (inclui cookies Flask)
      const response = await net.fetch(escposUrl);
      if (!response.ok) {
        return { ok: false, error: `Servidor retornou ${response.status} — verifique se está logado.` };
      }
      buffer = Buffer.from(await response.arrayBuffer());
    }

    // Salva em arquivo temporário
    const tmpFile = path.join(os.tmpdir(), `vendix_${Date.now()}.bin`);
    fs.writeFileSync(tmpFile, buffer);
    const aspas = t => String(t).replace(/['\u2018\u2019\u201a\u201b]/g, "$&$&");   // texto entre aspas simples do PowerShell

    // Envia RAW para a impressora via P/Invoke (igual ao win32print do Windows)
    const ps = `
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public class RawPrinter {
    [DllImport("winspool.Drv", EntryPoint="OpenPrinterW", SetLastError=true, CharSet=CharSet.Unicode)]
    public static extern bool OpenPrinter(string sz, out IntPtr hP, IntPtr pd);
    [DllImport("winspool.Drv", EntryPoint="ClosePrinter")]
    public static extern bool ClosePrinter(IntPtr hP);
    [DllImport("winspool.Drv", EntryPoint="StartDocPrinterA", SetLastError=true, CharSet=CharSet.Ansi)]
    public static extern int StartDocPrinter(IntPtr hP, Int32 level, [In, MarshalAs(UnmanagedType.LPStruct)] DocInfo di);
    [DllImport("winspool.Drv", EntryPoint="EndDocPrinter")]
    public static extern bool EndDocPrinter(IntPtr hP);
    [DllImport("winspool.Drv", EntryPoint="StartPagePrinter")]
    public static extern bool StartPagePrinter(IntPtr hP);
    [DllImport("winspool.Drv", EntryPoint="EndPagePrinter")]
    public static extern bool EndPagePrinter(IntPtr hP);
    [DllImport("winspool.Drv", EntryPoint="WritePrinter", SetLastError=true)]
    public static extern bool WritePrinter(IntPtr hP, IntPtr pBytes, Int32 dwCount, out Int32 dwWritten);
    [DllImport("winspool.Drv", EntryPoint="GetJobW", SetLastError=true)]
    public static extern bool GetJob(IntPtr hP, int job, int level, IntPtr buf, int tam, out int precisa);
    // Situacao da notinha na fila: -1 = ja saiu da fila (impressa)
    public static int Situacao(IntPtr hP, int job) {
        int n; GetJob(hP, job, 1, IntPtr.Zero, 0, out n);
        if (n <= 0) return -1;
        IntPtr b = Marshal.AllocHGlobal(n);
        try { return GetJob(hP, job, 1, b, n, out n) ? Marshal.ReadInt32(b, IntPtr.Size * 7) : -1; }
        finally { Marshal.FreeHGlobal(b); }
    }
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Ansi)]
    public class DocInfo {
        [MarshalAs(UnmanagedType.LPStr)] public string pDocName;
        [MarshalAs(UnmanagedType.LPStr)] public string pOutputFile;
        [MarshalAs(UnmanagedType.LPStr)] public string pDataType;
    }
}
"@ -ErrorAction Stop

$bytes = [System.IO.File]::ReadAllBytes('${aspas(tmpFile)}')
$hP = [IntPtr]::Zero
[RawPrinter]::OpenPrinter('${aspas(printerName)}', [ref]$hP, [IntPtr]::Zero) | Out-Null
$di = New-Object RawPrinter+DocInfo
$di.pDocName = "Vendix"
$di.pDataType = "RAW"
$job = [RawPrinter]::StartDocPrinter($hP, 1, $di)
[RawPrinter]::StartPagePrinter($hP) | Out-Null
$ptr = [System.Runtime.InteropServices.Marshal]::AllocHGlobal($bytes.Length)
[System.Runtime.InteropServices.Marshal]::Copy($bytes, 0, $ptr, $bytes.Length)
$written = 0
[RawPrinter]::WritePrinter($hP, $ptr, $bytes.Length, [ref]$written) | Out-Null
[System.Runtime.InteropServices.Marshal]::FreeHGlobal($ptr)
[RawPrinter]::EndPagePrinter($hP) | Out-Null
[RawPrinter]::EndDocPrinter($hP) | Out-Null
# Acompanha a fila: se a notinha nao sai, provavelmente a impressora foi trocada ou esta desligada
$parada = 0
if ($job -gt 0 -and $written -gt 0) {
  $ini = [Diagnostics.Stopwatch]::StartNew()
  while ($true) {
    $st = [RawPrinter]::Situacao($hP, $job)
    if ($st -eq -1 -or ($st -band 0x1184)) { break }       # saiu da fila, impressa ou sendo apagada
    $seg = $ini.Elapsed.TotalSeconds
    # imprimindo sem erro (0x10): impressora lenta, espera mais
    $limite = if (($st -band 0x10) -and -not ($st -band 0x662)) { 25 } else { 8 }
    if ($seg -ge $limite) { $parada = $job; break }
    Start-Sleep -Milliseconds 300
  }
}
[RawPrinter]::ClosePrinter($hP) | Out-Null
Write-Output "OK:$written"
Write-Output "PARADA:$parada"
`;
    // Execução ASSÍNCRONA via arquivo .ps1: não bloqueia o processo principal
    // do Electron (execSync congelava a UI) e preserva as quebras de linha do
    // here-string (achatar em uma linha quebrava o "@"..."@").
    const psFile = path.join(os.tmpdir(), `vendix_print_${Date.now()}.ps1`);
    fs.writeFileSync(psFile, '\ufeff' + ps, 'utf8');   // BOM: sem ele o PowerShell estraga nome com acento
    const result = await new Promise((resolve, reject) => {
      execFile('powershell',
        ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', psFile],
        { timeout: 45000, windowsHide: true, maxBuffer: 1024 * 1024 },
        (err, stdout) => err ? reject(err) : resolve((stdout || '').toString().trim()));
    });
    try { fs.unlinkSync(tmpFile); } catch (_) {}
    try { fs.unlinkSync(psFile); } catch (_) {}
    const parada = parseInt((/PARADA:(\d+)/.exec(result) || [])[1] || '0', 10);
    return { ok: true, written: (/OK:\d+/.exec(result) || [''])[0], parada };
  } catch (e) {
    return { ok: false, error: e.message };
  }
});
