# OpenZFS stable version
#
# FIXME: reset all kernel configs set to pkgrel=1 when this changes
#
openzfs_version="2.4.5"

# RC packages are currently disabled. These retained values are not production
# release inputs; review the complete RC path before updating or re-enabling it.
openzfs_rc_version="2.4.0-rc1"

# The OpenZFS source hashes are from github.com/openzfs/zfs/releases
zfs_src_hash="d67b9492c4457e0825fe9265e5a5fd4d7563b0d0a75ca91e5bcf9674f1d3dfec"
zfs_rc_src_hash="0068102a4162d7445b80218b882ff54e1acf3cfbeef909d53bd984ddcd9339b1"

zfs_initcpio_install_hash="c9d53245ce68ccc3e75ccec5390391a92227096e1771943ab0aaf64f977db7c0"
zfs_initcpio_hook_hash="0192bab80bf4bc028034b9e98b18975a0b1fd2acacae8ff8910f5cac0bf2488e"
zfs_initcpio_tpm2_provider_hash="bd346812225e9a2ef3b3f0541510b56e1506a699c47f6c0cd1ca4f35ccbc4364"
zfs_initcpio_zfsencryptssh_install="93e6ac4e16f6b38b2fa397a63327bcf7001111e3a58eb5fb97c888098c932a51"

# Notification address
email="jeezusjr@gmail.com"

# Repository path and name
repo_basename="archzfs"
repo_basepath="/repo"
repo_remote_basepath="/home/jalvarez/webapps/default"

# SSH login address (can use ssh config Hosts)
remote_login="webfaction"

# The signing key to use to sign packages
gpg_sign_key='0EE7A126'

chroot_path="/repo/chroot/x86_64/$(whoami)"

# Used to run mkaurball and mksrcinfo with lower privledges
makepkg_nonpriv_user="buildbot"
