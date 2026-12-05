param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("on", "off", "status")]
    [string]$Action,
    [string]$RemoteHost = $env:VICECLIPS_SSH_HOST,
    [string]$FlagPath = "/opt/gta6-clipper/workspace_data/.maintenance"
)

if (-not $RemoteHost) {
    throw "Define -RemoteHost 'user@your-server-ip' o la variable de entorno VICECLIPS_SSH_HOST."
}

switch ($Action) {
    "on" {
        ssh -o ServerAliveInterval=15 $RemoteHost "touch $FlagPath && echo MAINTENANCE_ON"
    }
    "off" {
        ssh -o ServerAliveInterval=15 $RemoteHost "rm -f $FlagPath && echo MAINTENANCE_OFF"
    }
    "status" {
        ssh -o ServerAliveInterval=15 $RemoteHost "if [ -f $FlagPath ]; then echo MAINTENANCE_ON; else echo MAINTENANCE_OFF; fi"
    }
}
