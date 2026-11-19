# pytest seccomp 来源与边界

seccomp-pytest.json原样取自Moby v27.5.1，提交614164846ca658ac675650f278394decebea2076，blob c4d91109c3a5b9be1a89d8fc8b0e820c9558c365。
[原文件](https://github.com/moby/moby/blob/614164846ca658ac675650f278394decebea2076/profiles/seccomp/default.json)，[Apache-2.0许可证](https://github.com/moby/moby/blob/614164846ca658ac675650f278394decebea2076/LICENSE)。通过只读GitHub MCP读取，未改原配置。

审阅要点：defaultAction=SCMP_ACT_ERRNO；mount/setns/unshare/bpf等受能力条件控制，Runner必须drop ALL且不privileged；clone限制namespace标志，clone3对无SYS_ADMIN返回ENOSYS。不是将全局unconfined当安全默认，也不声称此通用profile最小化了Python全部系统调用。

运行时核对文件SHA-256和容器实际security-opt JSON。只影响新建Runner，不修改Docker Engine/现有容器。network=none、非root、只读根/快照、资源限额和secret隔离是额外独立约束；Docker共享内核，不是面向任意恶意多租户代码的VM安全边界。
[Docker seccomp说明](https://docs.docker.com/engine/security/seccomp/)，[资源限制说明](https://docs.docker.com/engine/containers/resource_constraints/)。
