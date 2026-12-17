module.exports = {
  apps: [
    {
      name: "domain-checker",
      script: ".venv/bin/gunicorn",
      args: "app:app --bind 0.0.0.0:3055 --workers 2 --threads 4 --timeout 120 --keep-alive 5",
      cwd: "/home/pc-user/nv-dashboard/domain-checker",
      interpreter: "none",
      env: {
        FLASK_ENV: "production",
        PORT: "3055",
        DC_PORT: "3055",
      },
      autorestart: true,
      watch: false,
      max_memory_restart: "300M",
      log_date_format: "YYYY-MM-DD HH:mm:ss",
      error_file: "/home/pc-user/nv-dashboard/domain-checker/logs/error.log",
      out_file: "/home/pc-user/nv-dashboard/domain-checker/logs/out.log",
    },
  ],
};