import psutil
import time

def get_system_metrics():
    # 1. Percentagem de consumo de CPU
    cpu_percent = psutil.cpu_percent(interval=0.5)

    # 2. Utilização de Memória RAM (em GB)
    ram = psutil.virtual_memory()
    ram_used_gb = round(ram.used / (1024 ** 3), 1)
    ram_total_gb = round(ram.total / (1024 ** 3), 1)
    ram_percent = ram.percent

    # 3. Espaço em Disco no ponto de montagem do laboratório (/srv ou /)
    try:
        disk = psutil.disk_usage('/srv')
    except Exception:
        disk = psutil.disk_usage('/')
    
    disk_used_gb = round(disk.used / (1024 ** 3), 1)
    disk_total_gb = round(disk.total / (1024 ** 3), 1)
    disk_percent = disk.percent

    # 4. Tempo de Atividade (Uptime em horas)
    boot_time = psutil.boot_time()
    uptime_seconds = time.time() - boot_time
    uptime_hours = int(uptime_seconds // 3600)

    return {
        'cpu_percent': cpu_percent,
        'ram_used': ram_used_gb,
        'ram_total': ram_total_gb,
        'ram_percent': ram_percent,
        'disk_used': disk_used_gb,
        'disk_total': disk_total_gb,
        'disk_percent': disk_percent,
        'uptime_hours': uptime_hours,
        'timestamp': time.strftime('%H:%M:%S')
    }
