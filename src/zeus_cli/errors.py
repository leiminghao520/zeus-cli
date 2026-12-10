class CliError(RuntimeError):
    exit_code = 5


class ConfigError(CliError):
    exit_code = 2


class AuthError(CliError):
    exit_code = 3

    def __init__(self, reason):
        super().__init__(f"{reason}。请运行 agent-login https://zeus.tongdun.cn 后重试。")


class NotFoundError(CliError):
    exit_code = 4


class NetworkError(CliError):
    pass


class ResponseError(CliError):
    exit_code = 6


class UnknownSubmission(CliError):
    def __init__(self):
        super().__init__("结果不明，先用 ticket list 核对，不要重复提交")
