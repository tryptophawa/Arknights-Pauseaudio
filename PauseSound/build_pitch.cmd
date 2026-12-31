@echo off
setlocal
cd /d "%~dp0"
if not exist scratch mkdir scratch
set "TEMP=scratch"
set "TMP=%TEMP%"
set "_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH=1"
call "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"
nvcc --use-local-env -O3 -allow-unsupported-compiler -D_ALLOW_COMPILER_AND_STL_VERSION_MISMATCH -arch=sm_89 -gencode=arch=compute_75,code=sm_75 -gencode=arch=compute_86,code=sm_86 -gencode=arch=compute_89,code=sm_89 -gencode=arch=compute_89,code=compute_89 --shared pitch_scan.cu -o pitch_scan.dll -lcublas
exit /b %ERRORLEVEL%
