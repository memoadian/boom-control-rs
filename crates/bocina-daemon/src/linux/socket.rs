use std::fs;
use std::io;
use std::os::unix::fs::{DirBuilderExt, FileTypeExt, MetadataExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::time::Duration;

use anyhow::{Context, Result, bail};
use tokio::net::{UnixListener, UnixStream};
use tokio::time::timeout;

pub struct SocketPath(PathBuf);

impl SocketPath {
    pub async fn bind(path: PathBuf) -> Result<(Self, UnixListener)> {
        let directory = path.parent().context("Ruta de socket inválida.")?;
        ensure_private(directory)?;
        match fs::symlink_metadata(&path) {
            Ok(meta) if meta.file_type().is_socket() => {
                match timeout(Duration::from_secs(1), UnixStream::connect(&path)).await? {
                    Err(error) if error.kind() == io::ErrorKind::ConnectionRefused => {
                        fs::remove_file(&path)?
                    }
                    Err(error) => return Err(error.into()),
                    Ok(_) => bail!("Ya hay un servicio atendiendo {}", path.display()),
                }
            }
            Ok(_) => bail!("La ruta {} ya existe y no es un socket.", path.display()),
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => return Err(error.into()),
        }
        let listener = UnixListener::bind(&path)?;
        let cleanup = Self(path);
        fs::set_permissions(cleanup.path(), fs::Permissions::from_mode(0o600))?;
        Ok((cleanup, listener))
    }

    pub fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for SocketPath {
    fn drop(&mut self) {
        if fs::symlink_metadata(&self.0).is_ok_and(|meta| meta.file_type().is_socket()) {
            let _ = fs::remove_file(&self.0);
        }
    }
}

fn ensure_private(directory: &Path) -> Result<()> {
    match fs::DirBuilder::new().mode(0o700).create(directory) {
        Ok(()) => {}
        Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {}
        Err(error) => return Err(error.into()),
    }
    let metadata = fs::symlink_metadata(directory)?;
    if !metadata.is_dir()
        || metadata.uid() != rustix::process::getuid().as_raw()
        || metadata.permissions().mode() & 0o077 != 0
    {
        bail!(
            "El directorio del socket no es privado: {}",
            directory.display()
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn service_reclaims_a_stale_socket_and_removes_it_on_exit() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("boom-control-rs/control.sock");
        ensure_private(path.parent().unwrap()).unwrap();
        drop(UnixListener::bind(&path).unwrap());
        let (socket, listener) = SocketPath::bind(path.clone()).await.unwrap();
        assert_eq!(
            fs::metadata(&path).unwrap().permissions().mode() & 0o777,
            0o600
        );
        assert!(SocketPath::bind(path.clone()).await.is_err());
        drop(listener);
        drop(socket);
        assert!(!path.exists());
    }

    #[tokio::test]
    async fn service_never_removes_a_regular_file_at_its_socket_path() {
        let root = tempfile::tempdir().unwrap();
        let path = root.path().join("boom-control-rs/control.sock");
        ensure_private(path.parent().unwrap()).unwrap();
        fs::write(&path, "keep").unwrap();
        assert!(SocketPath::bind(path.clone()).await.is_err());
        assert_eq!(fs::read_to_string(path).unwrap(), "keep");
    }
}
