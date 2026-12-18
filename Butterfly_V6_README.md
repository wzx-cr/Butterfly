# Butterfly V6

V6 是单文件版本。所有 WAV 读取、实时采集、DSP、跟踪、录音、CSV、HTML 页面和官方轨迹比较都包含在 `Butterfly_DOA_V6.py` 中。

如果你把整个 `Butterfly_V6` 文件夹上传到仓库，先进入这个文件夹。

安装依赖：

```powershell
python -m pip install -r requirements-v6.txt
```

离线 WAV 回放只需要 NumPy。实时采集还需要 Windows 上的 `sounddevice`。

## 离线运行

```powershell
python Butterfly_DOA_V6.py ..\Recordings\Butterfly_2026-12-17_134623.wav --reference ..\Recordings\Butterfly_2026-12-17_134623_doa.txt
```

也可以使用：

```powershell
.\run_v6.bat ..\Recordings\Butterfly_2026-12-17_134623.wav --reference ..\Recordings\Butterfly_2026-12-17_134623_doa.txt
```

程序会生成 V6 CSV 和 HTML 页面，并输出三维误差、垂直角 MAE 和方位角 MAE。

## 实时运行

```powershell
python Butterfly_DOA_V6.py --live
```

需要连接 Soundskrit WDM-KS Raw 设备。录音、网页控制和 WAV 播放均由单文件程序提供。
实时 HTTP 服务运行在独立线程中，不会占用 DSP 消费循环。

## 垂直方向优化参数

默认参数为 `vertical_gain=1.45` 和 `vertical_bias=-3.5` 度。它们针对当前开发轨迹优化，属于可调参数。关闭垂直校正可以运行：

```powershell
python Butterfly_DOA_V6.py ..\Recordings\Butterfly_2026-12-17_134623.wav --vertical-gain 1 --vertical-bias 0 --no-browser
```

当前开发轨迹上的结果如下。

| 设置 | 三维平均误差 | 垂直角 MAE |
|---|---:|---:|
| V6 默认参数 | 18.96° | 13.77° |
| V6 关闭垂直校正 | 22.76° | 17.83° |

这个结果来自现有一条官方 TXT 比较轨迹。增加第二段真实录音后，应重新验证默认参数。

## 物理标定说明

官方 WXY 结构使用两个正交偶极子和一个中心全向 W 通道，通过偶极子与 W 的相位关系判断象限，再使用幅度关系估计方向。V6 保留了这个映射，并在频域先做 L/R/Z 复数响应补偿。当前 `calibration` 仍是经验模型，不能替代固定角度、固定距离的真实声源标定。
