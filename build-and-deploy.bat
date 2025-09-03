@echo off
echo Building and deploying Smartsheet Packages application...

REM Stop existing container
docker-compose down

REM Build new image
docker-compose build --no-cache

REM Start the application
docker-compose up -d

REM Show logs
echo Application started. Checking logs...
docker-compose logs -f packages-app