#!/bin/bash

# Script de inicio para Render
# Inicializa la base de datos y luego inicia la aplicación

echo " Iniciando aplicación Flask en Render..."

# Iniciar Gunicorn con el puerto de Render
echo " Iniciando Gunicorn en puerto $PORT..."
exec gunicorn app:app --bind 0.0.0.0:$PORT --workers 2 --timeout 120 --access-logfile - --error-logfile -
