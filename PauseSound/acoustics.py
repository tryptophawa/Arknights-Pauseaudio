"""Template indexing, phase-preserving whitening and FFT matched filtering."""
from pathlib import Path
from fractions import Fraction
from functools import lru_cache
import ctypes as ct
import hashlib
import os
import shutil
import subprocess
import sys
import uuid

import numpy as np
import soundfile as sf
from scipy import fft, signal

SR = 48000
DEC = 4
RATE = SR // DEC
N = 16384
WIDTH = 4096
STEP = N - WIDTH
RESOURCES = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
APP_ROOT = Path(sys.executable).parent if getattr(sys, 'frozen', False) else RESOURCES
if getattr(sys, 'frozen', False) and not (APP_ROOT / '模板库').exists() and (APP_ROOT.parent / '模板库').is_dir():
    APP_ROOT = APP_ROOT.parent
FORMATS = {'.wav', '.flac', '.ogg', '.aif', '.aiff', '.mp3', '.m4a', '.opus', '.aac'}
HANN = np.sqrt(np.hanning(256)).astype('f')


def decode(path):
    """Start of returned track is the first decoded audio sample, not the first video PTS."""
    path = Path(path)
    if path.suffix.lower() in FORMATS:
        try:
            x, sr = sf.read(path, dtype='float32', always_2d=True)
            if x.shape[1] <= 2 and len(x):
                return resample(x, sr)
        except sf.LibsndfileError:
            pass
    ffmpeg = RESOURCES / 'ffmpeg.exe'
    if not ffmpeg.is_file():
        ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise ValueError('没有找到 FFmpeg。请将 ffmpeg.exe 放回程序目录或安装到系统路径。')
    proc = subprocess.run([str(ffmpeg), '-nostdin', '-loglevel', 'error', '-i', str(path),
                           '-map', '0:a:0', '-ac', '2', '-ar', str(SR), '-f', 'f32le', '-'],
                          capture_output=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if proc.returncode or not proc.stdout:
        raise ValueError(f'读取音轨失败 {path.name} {proc.stderr.decode("utf-8","replace")[:300]}')
    return np.frombuffer(proc.stdout, dtype='<f4').reshape(-1, 2)


def resample(x, sr, target=SR, speed=1.0):
    if sr == target and speed == 1:
        return x
    if abs(speed * 100 - round(speed * 100)) > 1e-7:
        # A fractional playback rate can have a very large denominator.
        # Interpolate in the time domain, as for game sampler playback.
        at = np.arange(0.,len(x)-1,speed*sr/target)
        pos = at.astype(np.int32)
        frac = (at-pos).astype('f')
        if x.ndim==2:
            frac=frac[:,None]
        return x[pos] + (x[pos+1]-x[pos])*frac
    ratio = Fraction(target * 100, sr * round(speed * 100))
    if sr<target and target==SR and speed==1.:
        return signal.resample_poly(x,ratio.numerator,ratio.denominator,
                                    axis=0,window=('kaiser',8.6))
    return signal.resample_poly(x, ratio.numerator, ratio.denominator, axis=0)


def mono(x):
    return x[:, 0] if x.shape[1] == 1 else (x[:, 0] + x[:, 1]) * 0.5


def white(x):
    """Short-time spectral compression. Keep phase, reduce bass/tonal dominance."""
    x = np.r_[x[0], x[1:] - 0.96*x[:-1]]
    y = np.pad(x, (128, 256 - len(x) % 128))
    a = np.lib.stride_tricks.sliding_window_view(y, 256)[::128]
    b = fft.rfft(a * HANN)
    p = abs(b)
    b /= (p + 0.04*p.mean(axis=1, keepdims=True) + 0.0002)**0.8
    v = fft.irfft(b) * HANN
    return (v[:-1, 128:] + v[1:, :128]).ravel()[:len(x)]


def anchor(path, speed):
    try:
        x, sr = sf.read(path, dtype='float32', always_2d=True)
    except sf.LibsndfileError:
        x, sr = decode(path), SR
    if not len(x) or not np.isfinite(x).all():
        raise ValueError('空文件或采样数值异常')
    x = resample(mono(x), sr, RATE, speed)
    if len(x) < 240 or np.max(abs(x)) < 1e-5:
        raise ValueError('音效短于 20 毫秒或静音')
    z = white(x)
    # Use a distinctive section, even for files with a long quiet lead-in.
    c = np.cumsum(np.r_[0, z*z], dtype='d')
    size = min(len(z), WIDTH)
    offset = int(np.argmax(c[size:] - c[:-size]))
    v = z[offset:offset+size]
    return offset, size, v / max(1e-8, np.linalg.norm(v)), z[:1536]


def load_bank(folder, speed, progress, warnings):
    files = sorted(p for p in folder.rglob('*') if p.suffix.lower() in FORMATS and p.is_file())
    if not files:
        raise ValueError('所选模板库中没有找到音效，请选择包含 WAV 等音频文件的文件夹。')
    stamp = hashlib.sha256(f'v5-{speed}-{folder}'.encode())
    for p in files:
        stat = p.stat()
        stamp.update(f'{p}:{stat.st_mtime_ns}:{stat.st_size}\n'.encode())
    cache = Path(os.environ.get('PAUSESOUND_CACHE', Path(os.getenv('LOCALAPPDATA',Path.home())) / 'PauseSound' / 'cache')) / (stamp.hexdigest()[:24] + '.npz')
    if cache.is_file():
        try:
            with np.load(cache, allow_pickle=False) as d:
                paths = [files[i] for i in d['ids']]
                sizes, offsets, waves = d['sizes'], d['offsets'], d['waves']
                warnings.extend(d['errors'].tolist())
                return paths, sizes, offsets, waves, d['heads']
        except (OSError, ValueError, KeyError, IndexError):
            pass
    ids, sizes, offsets, errors = [], [], [], []
    waves = np.zeros((len(files), WIDTH), dtype='f')
    heads = np.zeros((len(files), 1536), dtype='f')
    for i, path in enumerate(files):
        if i % 64 == 0:
            progress(i/len(files), f'建立音效索引 {i} / {len(files)}')
        try:
            start, length, a, first = anchor(path, speed)
        except (OSError, RuntimeError, ValueError) as exc:
            errors.append(f'{path.name} {exc}')
            continue
        waves[len(ids), :length] = a
        heads[len(ids), :len(first)] = first
        ids.append(i)
        offsets.append(start)
        sizes.append(length)
    if not ids:
        raise ValueError('没有可用的模板。' + ' '.join(errors[:2]))
    waves = waves[:len(ids)]
    heads = heads[:len(ids)]
    sizes, offsets = np.int32(sizes), np.int32(offsets)
    warnings.extend(errors)
    try:
        cache.parent.mkdir(exist_ok=True,parents=True)
        tmp = cache.with_suffix('.' + uuid.uuid4().hex + '.npz')
        np.savez(tmp, ids=ids, sizes=sizes, offsets=offsets, waves=waves, heads=heads, errors=np.array(errors, dtype=str))
        os.replace(tmp, cache)
    except OSError:
        warnings.append('索引缓存无法写入，下次会重新索引。')
    return [files[i] for i in ids], sizes, offsets, waves, heads


@lru_cache(maxsize=1)
def cuda_scan():
    dll = RESOURCES / 'waveform_scan.dll'
    if not dll.exists() or os.name != 'nt':
        return None
    dirs = [RESOURCES]
    if os.getenv('CUDA_PATH'):
        dirs.append(Path(os.environ['CUDA_PATH']) / 'bin')
    handles = [os.add_dll_directory(str(p)) for p in dirs if p.is_dir()]
    try:
        lib = ct.CDLL(str(dll))
        lib.scan.argtypes = [ct.c_void_p]*4 + [ct.c_int]*3 + [ct.c_void_p, ct.c_int, ct.c_float]
        lib.scan.restype = ct.c_int
        lib.scan._directories = handles
        return lib.scan
    except OSError:
        return None


def cpu_scan(spec, en, waves, sizes, nsrc, level):
    # Same normalization, window positions and thresholds as scan.cu.
    result = []
    for i, (wave, n) in enumerate(zip(waves, sizes)):
        gate = max(level, 6.15 / np.sqrt(n))
        for a in range(0, len(spec), 24):
            b = a + 24
            cc = fft.irfft(spec[a:b] * wave.conj())[:, :STEP]
            den = en[a:b, n:n+STEP] - en[a:b, :STEP]
            scores = cc / np.sqrt(np.maximum(den, n*1e-6))
            for row, col in zip(*np.where((scores >= gate) & (cc >= np.roll(cc, 1, 1)) &
                                         (cc >= np.roll(cc, -1, 1)))):
                pos = (row+a)*STEP + col
                if pos < nsrc:
                    result.append((i, pos, scores[row, col]))
    return result


def extract_candidates(z, sizes, offsets, waves, progress, warnings, force_cpu=False):
    gpu = None if force_cpu else cuda_scan()
    peak_dtype = np.dtype([('id', 'i4'), ('pos', 'i4'), ('score', 'f4')])
    peaks = np.empty(200000, dtype=peak_dtype)
    results = []
    # Work in bounded-size tiles so long videos don't require an NxM matrix.
    tiles = 160
    batch = 1280 if gpu else 12
    total = len(waves)
    level = .095
    for start in range(0, len(z), tiles*STEP):
        remaining = min(len(z)-start, tiles*STEP)
        source = np.pad(z[start:start+tiles*STEP+WIDTH], (0,N))
        blocks = np.lib.stride_tricks.sliding_window_view(source,N)[::STEP][:(remaining+STEP-1)//STEP]
        spec = fft.rfft(blocks)
        en = np.zeros((len(blocks), N+1), dtype='f')
        np.cumsum(blocks*blocks, axis=1, dtype='d', out=en[:, 1:])
        i = 0
        while i < total:
            stop = min(i+batch,total)
            progress((start + remaining*i/total)/len(z),
                     f'{"显卡" if gpu else "CPU"} 比对 {start/RATE:.0f}–{(start+remaining)/RATE:.0f} 秒 · {i} / {total}')
            t = fft.rfft(waves[i:stop], N, workers=4)
            sz = sizes[i:stop]
            if gpu:
                num = gpu(spec.ctypes.data, en.ctypes.data, t.ctypes.data, sz.ctypes.data,
                          len(spec), len(t), remaining, peaks.ctypes.data, len(peaks), level)
                if num < 0:
                    warnings.append(f'显卡调用失败（{num}），已切换到 CPU。')
                    gpu, batch = None, 12
                    continue
                if num > len(peaks):
                    if batch == 1:
                        raise ValueError('单一模板产生过多候选。请检查是否有周期性噪音。')
                    batch = max(1, batch//2)
                    continue
                found = peaks[:num].tolist()
            else:
                found = cpu_scan(spec, en, t, sz, remaining, level)
            results.extend((i+int(j), int(pos)+start-int(offsets[i+j]), float(score))
                           for j,pos,score in found)
            i = stop
    return results, 'CUDA · cuFFT' if gpu else 'CPU · SciPy'

