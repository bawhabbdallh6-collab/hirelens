export class SafeError extends Error {
  readonly errorCode: string;
  readonly httpStatus: number;

  constructor(errorCode: string, httpStatus = 400) {
    super(errorCode);
    this.name = "SafeError";
    this.errorCode = errorCode;
    this.httpStatus = httpStatus;
  }
}

export function asSafeError(error: unknown): SafeError {
  return error instanceof SafeError
    ? error
    : new SafeError("INTERNAL_OPERATION_FAILED", 500);
}
